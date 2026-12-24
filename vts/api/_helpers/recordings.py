"""Deleting a run versus deleting a recording (vts-8w1r, vts-6ybt).

A task is one processing run; the recording is what the runs produced, and it
owns the artifact directory, the ASR segments, the chunks and the bindings.
The boundary is tested by deletion:

  * deleting a TASK forgets the history of one run and loses no result. The
    recording stays with its files and segments. The one exception is a run
    that left nothing behind — its recording was never listed and no other run
    exists: that empty recording goes with it, so a cancelled new task leaves
    no trace anywhere (spec, cancel case 1);
  * deleting a RECORDING deletes everything: every run (by cascade), the
    segments, chunks, bindings, tags, and the directory.

Files go only with the recording, and never when another recording or another
task still points at the same directory: removing it would destroy a live
recording's transcript and media, and no confirmation dialog was ever shown
for that. Both helpers decide BEFORE the rows go (the claims are rows too) and
return the directory for the caller to remove AFTER the commit, so a crash
between the two never leaves a row pointing at a directory that is gone.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple, TypeVar

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vts.db.models import AsrSegment, Recording, Task, TaskStatus
from vts.db.repo import Repo
from vts.pipeline.steps.base import run_in_thread
from vts.services import task_status
from vts.services.redis_bus import AnnouncedRun, announce_status
from vts.services.recording_state import (
    archived_is_complete,
    is_parked_rerun_options,
    is_rerun_options,
    state_after_deleting_run,
)

# The audit line of a delete goes out under this name.
logger = logging.getLogger("vts.api.recordings")

_T = TypeVar("_T")


async def _directory_claimed_elsewhere(
    session: AsyncSession, artifact_dir: str, *,
    recording_id: Any = None, task_id: Any = None,
) -> bool:
    """True when a recording other than `recording_id`, or a task that is
    neither `task_id` nor a run of `recording_id`, points at `artifact_dir`."""
    recording_filter = [Recording.artifact_dir == artifact_dir]
    if recording_id is not None:
        recording_filter.append(Recording.id != recording_id)
    other_recording = await session.scalar(
        select(Recording.id).where(*recording_filter).limit(1)
    )
    if other_recording is not None:
        return True
    task_filter = [Task.artifact_dir == artifact_dir]
    if task_id is not None:
        task_filter.append(Task.id != task_id)
    if recording_id is not None:
        task_filter.append(
            (Task.recording_id.is_(None)) | (Task.recording_id != recording_id)
        )
    other_task = await session.scalar(select(Task.id).where(*task_filter).limit(1))
    return other_task is not None


async def artifacts_removable_for_recording(
    session: AsyncSession, recording: Any
) -> bool:
    """True when deleting this recording may also remove its directory: it has
    one, and nothing outside this recording and its runs points at it."""
    artifact_dir = getattr(recording, "artifact_dir", None)
    if not artifact_dir:
        # `Path("")` is the current directory, not this recording's.
        return False
    return not await _directory_claimed_elsewhere(
        session, artifact_dir, recording_id=recording.id,
    )


async def artifacts_removable_for_task(session: AsyncSession, task: Any) -> bool:
    """True when deleting this task WITHOUT a recording may remove its
    directory: a legacy task, from before recordings, whose directory nothing
    else claims. A task with a recording never removes files itself — they are
    the recording's (see `delete_task`)."""
    artifact_dir = getattr(task, "artifact_dir", None)
    if not artifact_dir:
        return False
    return not await _directory_claimed_elsewhere(
        session, artifact_dir, task_id=getattr(task, "id", None),
    )


async def delete_recording(session: AsyncSession, recording: Any) -> Path | None:
    """Delete a recording and everything it holds; return its directory when
    the caller should remove it after committing, else None.

    One SQL delete: the database cascades to the runs (and their steps and
    delivery attempts), the ASR segments, the transcript chunks — each holds
    the text of its passage, so a "deleted" recording must not keep them
    answering searches (vts-t4kg) — the speaker bindings and the tags.
    """
    removable = await artifacts_removable_for_recording(session, recording)
    artifact_dir = recording.artifact_dir
    await session.execute(delete(Recording).where(Recording.id == recording.id))
    return Path(artifact_dir) if removable else None


async def delete_recording_and_files(
    session: AsyncSession,
    recording: Any,
    *,
    bus: Any,
    requested_by: str,
    acting_as: str,
    via: str,
) -> list[str]:
    """The whole "delete everything" action, shared by the HTTP route and the
    MCP tool: cancel every run, write the audit line, delete the rows, commit,
    then remove the directory. Returns the ids of the runs that went.

    Every run is cancelled first because the cascade removes them all, and a
    worker still running one would otherwise lose its rows and its directory
    mid-stage. Cancelling is best-effort: an unreachable Redis must not turn
    "delete this" into an error the user cannot act on.
    """
    import shutil

    # The runs first, then the recording, in id order: the order every other
    # writer takes (an archive, a Retry, a worker finishing a run). Deleting
    # the recording row first and the cascade's runs after would deadlock with
    # an archive that holds a run and waits for the recording.
    await lock_for_archive(session, Repo(session), [recording])
    runs = (
        await session.execute(
            select(Task.id, Task.user_id).where(Task.recording_id == recording.id)
        )
    ).all()
    run_ids = [run_id for run_id, _owner in runs]
    recording_id, owner_id = recording.id, recording.user_id
    for run_id in run_ids:
        # One by one: a failure for one run must not skip the others.
        try:
            await bus.request_cancel(run_id)
        except Exception:  # noqa: BLE001 - cancellation is best-effort
            logger.warning(
                "recording.delete could not cancel task_id=%s of recording_id=%s; "
                "a worker may still be running it",
                run_id,
                recording.id,
                exc_info=True,
            )
    # Audit, not debug output (vts-om71): an irreversible delete must say who
    # removed what. Both identities, because acting_as alone cannot tell a
    # user from an admin impersonating them.
    logger.info(
        "recording.delete via=%s requested_by=%s acting_as=%s recording_id=%s task_ids=%s",
        via,
        requested_by,
        acting_as,
        recording.id,
        ",".join(str(r) for r in run_ids),
    )
    artifact = await delete_recording(session, recording)
    await session.commit()
    # A list or page open in another tab learns that every run is gone.
    await announce_deleted(
        bus, [AnnouncedRun(str(owner), str(run_id), recording_id) for run_id, owner in runs]
    )
    await announce_recording_deleted(bus, owner_id, recording_id)
    if artifact is not None:
        await asyncio.to_thread(shutil.rmtree, artifact, True)
    return [str(r) for r in run_ids]


async def recording_has_partial_content(session: AsyncSession, recording: Recording) -> bool:
    """Text was produced: a transcript, or ASR segments of this recording.

    Media alone does not count: an upload's source file sits in the directory
    from the moment the task is created, so counting it would turn every
    cancelled upload into an "incomplete" row (spec cancel case 1).
    """
    if recording.transcript_path:
        return True
    found = await session.scalar(
        select(AsrSegment.id).where(AsrSegment.recording_id == recording.id).limit(1)
    )
    return found is not None


async def delete_task(session: AsyncSession, task: Any) -> Path | None:
    """Delete one run; return a directory the caller should remove after
    committing, else None.

    The recording stays — with its directory, segments and chunks — unless it
    has no content of its own: never listed, no other run, and no text. Then it
    goes too, files included (a first run cancelled before any text). With
    text but never listed, it is listed as incomplete instead.

    When the deleted run was the recording's `source_task_id`, the pointer is
    cleared BEFORE the row goes, so the database's SET NULL does not fire
    behind the loaded recording; `recordings.options` stays as it is.

    SQL deletes throughout: the recording's cascade may already have taken the
    task, and an ORM delete of a row that is gone would match nothing.
    """
    recording = await Repo(session).recording_for_task(task.id)
    if recording is None:
        removable = await artifacts_removable_for_task(session, task)
        artifact_dir = task.artifact_dir
        await session.execute(delete(Task).where(Task.id == task.id))
        return Path(artifact_dir) if removable else None

    other_runs = (
        await session.scalars(
            select(Task.id)
            .where(Task.recording_id == recording.id, Task.id != task.id)
            .order_by(Task.created_at.desc(), Task.id.desc())
        )
    ).all()
    if recording.listed_at is None and not other_runs:
        if not await recording_has_partial_content(session, recording):
            return await delete_recording(session, recording)
        # Cancel case 2: text exists, so the recording stays, listed as incomplete.
        Repo(session).list_partial_recording(recording)
        await session.flush()

    if recording.source_task_id == task.id:
        # The files and `recordings.options` are this run's results, which
        # overwrote any older run's: pointing at another run would mislabel
        # them. The next run that writes results sets the pointer again
        # (upsert_recording_for_task).
        recording.source_task_id = None
        await session.flush()
    await session.execute(delete(Task).where(Task.id == task.id))
    return None


async def cancel_and_delete_run(
    session: AsyncSession, repo: Repo, task: Task, *, settings: Any = None,
) -> Path | None:
    """Cancel a run if it is still going, settle its recording's state, delete it.

    Whether the run was active is read BEFORE it is marked canceled (after that
    it looks finished). The state is settled while `source_task_id` still names
    the pointer run, then `delete_task` does the rest. Returns what
    `delete_task` returns.

    A reprocessing run that has not completed takes the recording back to its
    previous version on the way out (`on_rerun_deleted`), state and pointer
    included; the rule for a deleted first run does not apply to it.
    """
    from vts.services.reprocess import lock_run_for_delete, on_rerun_deleted

    # Locked (task row first) and read afresh: a Retry, an archive or the
    # worker's failure hook may be writing the same recording right now.
    locked = await lock_run_for_delete(session, task)
    if locked is None:
        return None
    task = locked
    was_active = not task_status.is_finished(task.status)
    restored = await on_rerun_deleted(session, task, settings=settings)
    await repo.cancel_run_before_delete(task)
    if was_active and not restored:
        recording = await Repo(session).recording_for_task(task.id)
        if recording is not None:
            newest = await repo.latest_task_for_recording(recording.user_id, recording.id)
            pointer_id = recording.source_task_id
            pointer = (
                await session.get(Task, pointer_id)
                if pointer_id is not None and pointer_id != task.id
                else None
            )
            archived_complete = (
                pointer is not None
                and TaskStatus(pointer.status) is TaskStatus.archived
                and archived_is_complete(
                    transcript_path=recording.transcript_path,
                    summary_path=recording.summary_path,
                    prompt_results=recording.prompt_results,
                    options=pointer.options or {},
                )
            )
            state = state_after_deleting_run(
                was_active=True,
                is_newest=newest is not None and newest.id == task.id,
                deleted_is_pointer=pointer_id in (None, task.id),
                pointer_status=pointer.status if pointer is not None else None,
                archived_complete=archived_complete,
            )
            if state is not None:
                recording.state = state
                await session.flush()
    return await delete_task(session, task)


async def finish_requested_delete(
    session: AsyncSession, run_id: Any, *, settings: Any = None,
) -> "AnnouncedRun | None":
    """Delete a run whose delete was requested while a worker held it.

    The worker calls this once it has let go of the run (and the start-up
    sweep for runs left over), so restoring the recording's previous version
    races nobody. Locks the run, deletes it as `cancel_and_delete_run` does,
    commits once, and removes a directory that may go. Returns the run for
    the `deleted` announcement, or None when there was nothing to delete.
    """
    import shutil

    from sqlalchemy import select

    task = await session.scalar(
        select(Task).where(Task.id == run_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None or not (task.options or {}).get("delete_requested"):
        await session.commit()
        return None
    deleted = AnnouncedRun.of(task)
    artifact = await cancel_and_delete_run(session, Repo(session), task, settings=settings)
    await session.commit()
    if artifact is not None:
        await asyncio.to_thread(shutil.rmtree, artifact, True)
    return deleted


async def remove_files_of_deleted_run(
    session: AsyncSession, run_id: Any, recording_id: Any, artifact_dir: str,
) -> bool:
    """Remove what a worker wrote after its run was deleted together with the
    recording. Returns whether a directory was removed.

    A delete removes the files at once, while the worker may be in the middle
    of a step and create the directory again (vts-4hcf). The worker calls this
    once it has let go of the run, so nobody writes there any more. Nothing is
    removed while the run or its recording exists, wherever they point now, or
    while another recording or run points there.
    """
    import shutil

    if not artifact_dir or await session.scalar(select(Task.id).where(Task.id == run_id)):
        return False
    if recording_id is not None and await session.scalar(
        select(Recording.id).where(Recording.id == recording_id)
    ):
        return False
    if await _directory_claimed_elsewhere(session, artifact_dir):
        return False
    path = Path(artifact_dir)
    if not await asyncio.to_thread(path.is_dir):
        return False
    await asyncio.to_thread(shutil.rmtree, path, True)
    if await asyncio.to_thread(path.exists):
        logger.warning("files of the deleted run %s are left in %s", run_id, path)
        return False
    return True


async def finish_requested_deletes(
    session: AsyncSession, *, settings: Any = None,
) -> "list[AnnouncedRun]":
    """`finish_requested_delete` for every run still marked, for the worker's
    start: a worker that died before letting go never deleted them."""
    from sqlalchemy import select

    run_ids = (await session.scalars(
        select(Task.id).where(Task.options["delete_requested"].as_string().isnot(None))
    )).all()
    await session.commit()
    deleted: list[AnnouncedRun] = []
    for run_id in run_ids:
        try:
            done = await finish_requested_delete(session, run_id, settings=settings)
        except Exception:  # noqa: BLE001 - one run must not stop the others
            await session.rollback()
            logger.exception("deleting requested run %s failed", run_id)
            continue
        if done is not None:
            deleted.append(done)
    return deleted


async def rename_recording_for_task(session: AsyncSession, task: Any) -> None:
    """Carry a task rename through to the recording it produced.

    Renaming is a task action, but the LIBRARY is where the name is read — so a
    rename that stopped at the task would leave the library showing the old one
    with no way to correct it. Clearing the title falls back to the source name
    rather than blanking it: an empty field means "use the default", not "have
    no name".
    """
    from vts.services.recording_meta import recording_display_name

    # Any run of the recording, not only the current one (vts-6ybt).
    recording = await Repo(session).recording_for_task(task.id)
    if recording is None:
        return
    # A recording that was named by hand has stopped following its task.
    if recording.title_is_custom:
        return
    recording.title = recording_display_name(task.source_title, task.source_url)
    await session.flush()


async def rename_recording(session: AsyncSession, recording: Any, name: Any) -> None:
    """Name a recording in its own right.

    Marks the name as the user's, so neither a task rename nor the next
    pipeline run replaces it. An empty name clears the flag and restores the
    derived one — that is the way back, and without it naming a recording once
    would cut it off from its task permanently.
    """
    from vts.services.recording_meta import recording_display_name

    cleaned = str(name).strip() if isinstance(name, str) else ""
    if cleaned:
        recording.title = cleaned[:500]
        recording.title_is_custom = True
    else:
        recording.title_is_custom = False
        # The run whose results are current, else the newest run: with the
        # pointer cleared (its run deleted) the name still comes from the
        # source title the runs share (vts-6ybt).
        task = None
        if recording.source_task_id is not None:
            task = await session.get(Task, recording.source_task_id)
        if task is None:
            task = await Repo(session).latest_task_for_recording(
                recording.user_id, recording.id
            )
        source_title = task.source_title if task is not None else None
        recording.title = recording_display_name(source_title, recording.source_url)
    await session.flush()


# A run in one of these statuses may still read or write the directory, so the
# recording cannot be archived under it. `failed` and `awaiting_input` are
# settled until the user acts, and archiving is such an act.
_ARCHIVE_BLOCKING_STATUSES = frozenset({
    TaskStatus.queued, TaskStatus.running, TaskStatus.waiting, TaskStatus.paused,
})
# What archiving a recording moves its runs to `archived` from.
_ARCHIVED_FROM_STATUSES = frozenset({
    TaskStatus.completed, TaskStatus.failed, TaskStatus.awaiting_input,
})


async def recording_runs(session: AsyncSession, recording: Recording) -> list[Task]:
    """Every run of a recording: linked by `recording_id`, plus the run it
    points at, which a legacy task may reach only through `source_task_id`."""
    clauses = [Task.recording_id == recording.id]
    if recording.source_task_id is not None:
        clauses.append(Task.id == recording.source_task_id)
    stmt = (
        select(Task).where(or_(*clauses)).order_by(Task.created_at.desc(), Task.id.desc())
        # Statuses as they are now, over whatever the session holds.
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


def _blocks_archive(run: Task) -> bool:
    status = TaskStatus(run.status)
    if status in _ARCHIVE_BLOCKING_STATUSES:
        return True
    # A rerun waiting for voices, or failed with the recording still showing
    # its results, holds the recording between two versions: archiving would
    # settle it as it is. The user cancels the rerun first, which restores the
    # previous version (vts-6ybt). A parked failed rerun is settled already.
    if is_rerun_options(run.options):
        if status is TaskStatus.awaiting_input:
            return True
        if status is TaskStatus.failed and not is_parked_rerun_options(run.options):
            return True
    return False


def archive_blocking_run(runs: list[Task]) -> Task | None:
    """The run that keeps the recording from being archived, if any."""
    return next((run for run in runs if _blocks_archive(run)), None)


class ArchiveOutcome(NamedTuple):
    """What `archive_recording` did: "archived", "in_progress", "shared" or
    "unsettled", the runs it moved to `archived`, with "in_progress" the
    status of the run in the way, and with "unsettled" the refusal's code."""

    status: str
    moved: list[AnnouncedRun]
    blocking: TaskStatus | None = None
    reason: str | None = None


async def lock_for_archive(
    session: AsyncSession, repo: Repo, recordings: Iterable[Recording],
    *, tasks: Iterable[Task] = (),
) -> None:
    """Lock everything an archive of `recordings` (and of `tasks`, legacy
    ones without a recording) decides on, until the next commit.

    In the order every writer takes the locks: the runs first (a Retry, a
    worker finishing a run, a delete hold the run and then write the
    recording), then the recordings. Each in id order over ALL of them, so
    two batches naming the same recordings in another order cannot deadlock
    (vts-uz3u)."""
    recordings = list(recordings)
    run_ids = {task.id for task in tasks}
    for recording in recordings:
        run_ids.update(run.id for run in await recording_runs(session, recording))
    for run_id in sorted(run_ids, key=str):
        await repo.lock_task(run_id)
    for recording_id in sorted({recording.id for recording in recordings}, key=str):
        await _lock_recording(session, recording_id)


async def _lock_recording(session: AsyncSession, recording_id: uuid.UUID) -> Recording | None:
    return await session.scalar(
        select(Recording).where(Recording.id == recording_id).with_for_update()
        .execution_options(populate_existing=True)
    )


async def archive_recording(
    session: AsyncSession, repo: Repo, recording: Recording
) -> ArchiveOutcome:
    """Archive a recording in the database (vts-6ybt). The caller has locked
    it (`lock_for_archive`), commits, then frees its media
    (`strip_archived`) and announces the runs moved (`announce_archived`).

    Returns "in_progress", changing nothing, while a run of it may still touch
    the directory, and "shared", changing nothing, while another recording or
    a task outside this recording points at the same directory: stripping it
    would take that one's media too, unasked (the guard delete uses).
    "unsettled", archiving nothing, while the files may be another version's
    than the recording's rows say (`_settle_for_archive`).
    Otherwise stamps `archived_at` once, moves each finished run to `archived`
    (so it leaves Processing) and lists the recording: an archived recording
    is not in Processing, so it must be in the Library even without text.
    Works for a recording with no run; repeating it changes nothing and
    returns "archived".
    """
    from vts.db.models import utcnow

    # Read again under the recording's lock: a start inserts its run before
    # it locks the recording, so one that committed meanwhile is seen, and
    # one still in flight waits behind this lock and then finds the recording
    # archived.
    runs = await recording_runs(session, recording)
    blocking = archive_blocking_run(runs)
    if blocking is not None:
        return ArchiveOutcome("in_progress", [], TaskStatus(blocking.status))
    # `source_task_id` too: a legacy run reaches the recording only through
    # it, and its own directory is not a foreign claim.
    if recording.artifact_dir and await _directory_claimed_elsewhere(
        session, recording.artifact_dir,
        recording_id=recording.id, task_id=recording.source_task_id,
    ):
        return ArchiveOutcome("shared", [])
    refused = await _settle_for_archive(session, runs)
    if refused is not None:
        return ArchiveOutcome("unsettled", [], reason=refused)
    if recording.archived_at is None:
        recording.archived_at = utcnow()
    moved: list[AnnouncedRun] = []
    for run in runs:
        if TaskStatus(run.status) in _ARCHIVED_FROM_STATUSES:
            await repo.set_task_status(run, TaskStatus.archived)
            moved.append(AnnouncedRun(str(run.user_id), str(run.id), recording.id))
    repo.ensure_listed(recording)
    await session.flush()
    return ArchiveOutcome("archived", moved)


async def _settle_for_archive(session: AsyncSession, runs: list[Task]) -> str | None:
    """An archive keeps the files as they are for good: nothing settles them
    afterwards, and the versions that hold the right ones go in time. So they
    are settled first, and an archive that cannot have it is refused: returns
    the refusal's code then, else None. So is one of a run with an edit that
    still waits: applied later, it would find the media gone. The caller holds
    the locks of an archive."""
    from vts.services.reprocess import EditWaiting, FilesUnsettled, settle_files_or_refuse

    for run in runs:
        if run.pending_edit and TaskStatus(run.status) in (
            TaskStatus.failed, TaskStatus.awaiting_input,
        ):
            return EditWaiting().reason
        try:
            await settle_files_or_refuse(session, run)
        except FilesUnsettled as exc:
            return exc.reason
    return None


async def strip_archived(
    session: AsyncSession, repo: Repo, *,
    recording_ids: Iterable[uuid.UUID] = (), task_ids: Iterable[uuid.UUID] = (),
) -> None:
    """Free the media of what an archive has just committed (`task_ids`: legacy
    tasks without a recording): strip each directory down to what it keeps.

    After the commit, because a rollback cannot bring the media back. A
    recording at a time, its row locked and read afresh: a delete coming in
    between waits, or has taken the row, and then the directory is its to
    remove. A directory that cannot be stripped is logged and the archive
    stands; the next worker start (`finish_archives`) or archiving the
    recording again strips it.
    """
    from types import SimpleNamespace

    from vts.api._helpers import artifact_store

    async def _strip(artifact_dir: str, kept: Any) -> None:
        await asyncio.to_thread(artifact_store.archive_artifact_dir, artifact_dir, kept)

    for recording_id in recording_ids:
        try:
            recording = await _lock_recording(session, recording_id)
            if recording is not None and recording.archived_at is not None:
                # A plain snapshot: the ORM object stays on this thread.
                await _strip(recording.artifact_dir, SimpleNamespace(
                    transcript_path=recording.transcript_path,
                    summary_path=recording.summary_path,
                ))
            await session.commit()
        except Exception:  # noqa: BLE001 - logged, the archive is committed
            logger.exception("could not free the media of archived recording %s", recording_id)
            await session.rollback()
    for task_id in task_ids:
        try:
            task = await repo.lock_task(task_id)
            if task is not None and task.status == TaskStatus.archived:
                await _strip(task.artifact_dir, None)
            await session.commit()
        except Exception:  # noqa: BLE001 - logged, the archive is committed
            logger.exception("could not free the media of archived task %s", task_id)
            await session.rollback()


async def _look_in_thread(look: Callable[[], _T]) -> _T:
    """Run a function that only reads files in a daemon thread. Unlike
    `asyncio.to_thread`'s, nothing waits for it, neither a cancelled caller nor
    the end of the process: on a disk that does not answer it may never end."""
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[_T] = loop.create_future()

    def _settle(result: Any, error: BaseException | None) -> None:
        if answer.done():
            return
        if error is not None:
            answer.set_exception(error)
        else:
            answer.set_result(result)

    def _run() -> None:
        result, error = None, None
        try:
            result = look()
        except Exception as exc:  # noqa: BLE001 - raised in the caller
            error = exc
        # The loop is closed when the process went on without this thread.
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(_settle, result, error)

    threading.Thread(target=_run, name="look-at-files", daemon=True).start()
    return await answer


async def finish_archives(session: AsyncSession) -> int:
    """Once after the worker's start: free the media an archive left behind
    because the process ended after its commit, or a file could not be deleted
    (vts-3lb4). Returns how many recordings were freed.

    Runs beside the queue. A cancelled call leaves the look at the directories
    behind, but waits for a deletion: the recording's locks must outlive it.

    It deletes user files, so it acts only on a recording that is archived
    when looked at under the locks an archive takes, and only where an archive
    would act now: no run in progress, the directory nobody else's. The files
    are the recording's own: the archive settled them before it committed.
    """
    from types import SimpleNamespace

    from vts.api._helpers import artifact_store

    archived = (await session.execute(
        select(Recording.id, Recording.artifact_dir).where(Recording.archived_at.is_not(None))
    )).all()
    await session.commit()

    def _unfinished() -> list[uuid.UUID]:
        found = []
        for recording_id, artifact_dir in archived:
            try:
                if artifact_store.archive_unfinished(artifact_dir):
                    found.append(recording_id)
            except OSError:
                logger.exception("could not look at archived recording %s", recording_id)
        return found

    repo, freed = Repo(session), 0
    for recording_id in await _look_in_thread(_unfinished):
        try:
            recording = await session.get(Recording, recording_id, populate_existing=True)
            if recording is not None:
                await lock_for_archive(session, repo, [recording])
                recording = await _lock_recording(session, recording_id)
            if (
                recording is not None
                and recording.archived_at is not None
                and archive_blocking_run(await recording_runs(session, recording)) is None
                and not await _directory_claimed_elsewhere(
                    session, recording.artifact_dir,
                    recording_id=recording.id, task_id=recording.source_task_id,
                )
            ):
                await run_in_thread(
                    artifact_store.archive_artifact_dir, recording.artifact_dir,
                    SimpleNamespace(
                        transcript_path=recording.transcript_path,
                        summary_path=recording.summary_path,
                    ),
                )
                freed += 1
                logger.info("freed the media of archived recording %s", recording_id)
            await session.commit()
        except Exception:  # noqa: BLE001 - logged, the others still get theirs
            logger.exception("could not free the media of archived recording %s", recording_id)
            await session.rollback()
    return freed


async def _announce_status(
    bus: Any, moved: list[AnnouncedRun], status: str, action: str,
) -> None:
    for run in moved:
        await announce_status(bus, run, status, action=action)


async def announce_archived(bus: Any, moved: list[AnnouncedRun]) -> None:
    """Say that each run moved to `archived`, so a list open in another tab
    drops or repaints it. Call it after the commit. Best-effort: the archive
    is committed, and an unreachable Redis must not turn it into an error."""
    await _announce_status(bus, moved, TaskStatus.archived.value, "archive")


async def announce_paused(bus: Any, paused: list[AnnouncedRun]) -> None:
    """Say that each run was paused. Call it after the commit; best-effort,
    as `announce_archived`."""
    await _announce_status(bus, paused, TaskStatus.paused.value, "pause")


async def announce_running(bus: Any, running: list[AnnouncedRun]) -> None:
    """Say that each run goes on: resumed while a worker still had it. Call it
    after the commit; best-effort, as `announce_archived`."""
    await _announce_status(bus, running, TaskStatus.running.value, "resume")


async def announce_queued(bus: Any, queued: list[AnnouncedRun]) -> None:
    """Say that each run was queued again (resume, Retry). Call it after the
    commit; best-effort, as `announce_archived`."""
    await _announce_status(bus, queued, TaskStatus.queued.value, "resume")


# Not a TaskStatus: no row carries it. It says the run itself is gone. A
# recording page detaches from the run and keeps the recording's media
# (`canceled` would mean the media is gone); a list drops the row, since it
# is outside Processing.
RUN_DELETED_STATUS = "deleted"


async def announce_deleted(bus: Any, deleted: list[AnnouncedRun]) -> None:
    """Say that each run is gone, as status `deleted`. Call it after the
    commit; best-effort, as `announce_archived`."""
    await _announce_status(bus, deleted, RUN_DELETED_STATUS, "delete")


async def announce_recording_deleted(bus: Any, owner_id: Any, recording_id: Any) -> None:
    """Say that a recording is gone (`recording_deleted`, no run named): it may
    have had no run left to say it with (vts-dzin). Call it after the commit;
    best-effort, as `announce_archived`."""
    try:
        await bus.publish_event(
            user_id=str(owner_id), task_id="", event="recording_deleted",
            data={"recording_id": str(recording_id)},
        )
    except Exception:  # noqa: BLE001 - logged
        logger.warning(
            "delete could not announce recording_id=%s", recording_id, exc_info=True,
        )
