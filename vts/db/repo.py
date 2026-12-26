from __future__ import annotations

from collections.abc import Collection, Iterable
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import true as sa_true
from sqlalchemy import Text, and_, case, delete, exists, false, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload, undefer
from sqlalchemy.orm.attributes import set_committed_value

from vts.db.models import (
    ApiToken,
    AsrSegment,
    DeliveryAttempt,
    DeliveryCredential,
    DeliveryStatus,
    DeliveryTarget,
    MatchDecision,
    Recording,
    RecordingState,
    Preset,
    Prompt,
    Speaker,
    RecordingTag,
    Step,
    StepStatus,
    Tag,
    Task,
    TaskStatus,
    User,
    UserStepWeights,
    VoiceSample,
)
from vts.metrics.step_weights import PROMPT_STEP, SCALED_STEPS, StepDuration, StepSample
from vts.services import task_status
from vts.services.asr_payload import decompose_raw_json
from vts.services.tags import TagExists, TagNameError, dedupe_names, normalize_tag_name, tag_key
from vts.services.recording_meta import (
    language_code,
    recording_display_name,
    recording_options_snapshot,
)
from vts.services.recording_state import (
    initial_state,
    is_parked_rerun_options,
    is_rerun_options,
    state_for_status,
)
from vts.services.delivery_status import RETRYABLE_STATUSES

# The shortest recording a long step is measured by.
_MIN_MEASURED_AUDIO_SEC = 60.0

# Sentinel for "argument not given", distinct from an explicit None (which
# clears a field).
UNSET: Any = object()


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def _run_of(recording, task):
    """Join condition: `task` is a run of `recording` (vts-6ybt).

    By `tasks.recording_id`, which every run carries; a legacy task without
    the link is matched through the recording that points at it."""
    return or_(
        recording.id == task.recording_id,
        and_(task.recording_id.is_(None), recording.source_task_id == task.id),
    )


def _is_run_of_any(recording_ids):
    """WHERE clause on `Task`: it is a run of one of these recordings (ids or a
    subquery of them), by the same link as `_run_of`.

    Two plain IN lists and not `_run_of` in an EXISTS: its OR leaves the
    database comparing every task with every recording (seconds at 20,000)."""
    rec = aliased(Recording)
    legacy = select(rec.source_task_id).where(rec.id.in_(recording_ids), rec.source_task_id.is_not(None))
    return or_(
        and_(Task.recording_id.is_not(None), Task.recording_id.in_(recording_ids)),
        and_(Task.recording_id.is_(None), Task.id.in_(legacy)),
    )


def _recordings_of_runs(task_ids: list[uuid.UUID]):
    """Ids of the recordings these runs belong to, as a subquery."""
    # Aliased: the caller's outer query is on `recordings` too, and an
    # unaliased subquery would correlate to it.
    rec = aliased(Recording)
    run = aliased(Task)
    return (
        select(rec.id)
        .join(run, _run_of(rec, run))
        .where(run.id.in_(task_ids))
    )


def _tag_clause(
    tags: list[str],
    tag_match: Literal["all", "any"],
    recording_link,
):
    """WHERE clause for "the recording carries these tags" (vts-qwcj).

    One correlated EXISTS per tag key, so the database does the matching and no
    id list is loaded into Python. `recording_link(rec)` ties the aliased
    recording `rec` to the outer row (the recording itself, or the task it was
    made from). The tag must belong to the recording's own user, so another
    user's tag of the same key can never match.

    Names that cannot be tags (empty, too long) are unknown names: with "all"
    one unknown name empties the result, with "any" it is ignored and only an
    all-unknown list empties it.
    """
    keys: list[str] = []
    unknown = False
    for raw in tags:
        try:
            key = tag_key(raw)
        except TagNameError:
            unknown = True
            continue
        if key not in keys:
            keys.append(key)
    if tag_match == "all" and unknown:
        return false()
    if not keys:
        return false()

    def has(key: str):
        rec = aliased(Recording)
        return exists(
            select(1)
            .select_from(RecordingTag)
            .join(Tag, Tag.id == RecordingTag.tag_id)
            .join(rec, rec.id == RecordingTag.recording_id)
            .where(Tag.name_key == key, Tag.user_id == rec.user_id, recording_link(rec))
        )

    clauses = [has(k) for k in keys]
    return and_(*clauses) if tag_match == "all" else or_(*clauses)


def _current_bindings(user_id: uuid.UUID) -> Any:
    """(recording_id, speaker_id) of the user's labels as they stand: the
    LATEST decision per label, the reduction of `_latest_names_by_label`.
    A person a label was later taken from is not in it (vts-g4sv); one
    since deleted has NULL for `speaker_id`."""
    return (
        select(MatchDecision.recording_id, MatchDecision.speaker_id)
        .where(MatchDecision.user_id == user_id, MatchDecision.recording_id.isnot(None))
        .distinct(MatchDecision.recording_id, MatchDecision.speaker_label)
        .order_by(
            MatchDecision.recording_id, MatchDecision.speaker_label,
            MatchDecision.created_at.desc(), MatchDecision.id.desc(),
        )
        .subquery()
    )


def _recordings_featuring(
    user_id: uuid.UUID,
    speaker_ids: list[uuid.UUID],
    match: Literal["all", "any"] = "all",
):
    """Subquery: ids of the recordings these people are identified in — the one
    membership rule behind the web and the MCP `person` filters (vts-tjn4).

    Only the user's own people count, so another user's or an unknown id
    matches nothing: with "all" it empties the result, with "any" it is ignored.
    """
    wanted = set(speaker_ids)
    now = _current_bindings(user_id).c
    own = select(Speaker.id).where(Speaker.user_id == user_id, Speaker.id.in_(wanted))
    stmt = select(now.recording_id).where(now.speaker_id.in_(own))
    if match == "all":
        stmt = stmt.group_by(now.recording_id).having(
            func.count(func.distinct(now.speaker_id)) == len(wanted)
        )
    return stmt


@dataclass(frozen=True)
class RecordingFilters:
    """What narrows the recording library, built once by the caller and handed
    to both the page query and the count so the two cannot disagree.

    The keyset cursors (`before` / `after`) are deliberately not part of it:
    they position a page, and the count never takes them.
    """

    q: str | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    task_ids: list[uuid.UUID] | None = None
    # The web's person filter: speaker ids, matched by `_recordings_featuring`.
    persons: list[uuid.UUID] | None = None
    person_match: Literal["all", "any"] = "all"
    # The MCP voice filters, already resolved to recording ids.
    recording_ids: list[uuid.UUID] | None = None
    exclude_recording_ids: list[uuid.UUID] | None = None
    tags: list[str] | None = None
    tag_match: Literal["all", "any"] = "all"
    # Only recordings the owner has not opened yet (`seen_at IS NULL`).
    only_new: bool = False


class Repo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create_user(self, username: str) -> User:
        stmt = select(User).where(User.username == username)
        user = await self.session.scalar(stmt)
        if user:
            return user
        # Check-then-insert races: two concurrent first requests for the same
        # new user both saw "no row" and the loser hit the unique constraint as
        # a 500 (vts-76y). Insert with ON CONFLICT DO NOTHING, then re-select —
        # whoever lost the race reads the winner's row.
        await self.session.execute(
            pg_insert(User.__table__)
            .values(username=username)
            .on_conflict_do_nothing(index_elements=[User.__table__.c.username])
        )
        await self.session.flush()
        user = await self.session.scalar(stmt)
        if user is None:  # pragma: no cover - the row was just inserted
            raise RuntimeError(f"user {username!r} vanished after insert")
        return user

    async def list_usernames(self) -> list[str]:
        stmt = select(User.username).order_by(User.username.asc())
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def get_user_by_username(self, username: str) -> User | None:
        stmt = select(User).where(User.username == username)
        return await self.session.scalar(stmt)

    async def get_user_preferred_ytdlp_client(self, user_id: uuid.UUID) -> str | None:
        stmt = select(User.preferred_ytdlp_client).where(User.id == user_id)
        return await self.session.scalar(stmt)

    async def set_user_preferred_ytdlp_client(self, user_id: uuid.UUID, player_client: str | None) -> None:
        stmt = select(User).where(User.id == user_id)
        user = await self.session.scalar(stmt)
        if user is None:
            return
        user.preferred_ytdlp_client = player_client
        await self.session.flush()

    async def create_task(
        self,
        user_id: uuid.UUID,
        source_url: str,
        options: dict[str, object],
        artifact_dir: str,
        task_id: uuid.UUID | None = None,
        source_title: str | None = None,
    ) -> Task:
        task = Task(
            id=task_id or uuid.uuid4(),
            user_id=user_id,
            source_url=source_url,
            source_title=source_title,
            options=options,
            artifact_dir=artifact_dir,
            status=TaskStatus.queued,
        )
        self.session.add(task)
        # Flushed first: the flush assigns the defaults (created_at) that the
        # recording copies below.
        await self.session.flush()
        # The recording exists from the moment the task does, so its state can
        # follow the pipeline (vts-lzad). It stays out of the library until it
        # has text.
        recording = Recording(
            user_id=user_id,
            source_task_id=task.id,
            artifact_dir=artifact_dir,
            title=recording_display_name(source_title, source_url),
            source_url=source_url,
            recorded_at=task.created_at,
            state=RecordingState.processing,
            # An explicit choice is known now (later updates come from
            # set_detected_language and upsert_recording_for_task). Without
            # it the player and subtitles of a running task, which read the
            # recording, labelled voices in English (vts-lzad).
            language=language_code(
                options.get("language") if isinstance(options, dict) else None
            ),
        )
        self.session.add(recording)
        await self.session.flush()
        # The task is the recording's first run (vts-6ybt).
        task.recording_id = recording.id
        await self.session.flush()
        return task

    async def create_task_for_recording(
        self,
        recording: Recording,
        options: dict[str, object],
        *,
        user_id: uuid.UUID,
        task_id: uuid.UUID | None = None,
    ) -> Task:
        """A new run of a recording that already exists (vts-6ybt).

        `user_id` is who asks for the run: a recording of another user raises
        LookupError, the same answer as a recording that does not exist.

        No recording is created, and `source_task_id` stays on the run whose
        results are current: a queued run has produced nothing yet.
        `upsert_recording_for_task` moves it when this run writes its results.

        The run works in the recording's directory, and its source is the one
        the recording was made from — taken from the latest run, which also
        carries the source title the recording's default name is built from.
        """
        if recording.user_id != user_id:
            raise LookupError(f"recording {recording.id} not found")
        latest = await self.latest_task_for_recording(recording.user_id, recording.id)
        source_url = (
            latest.source_url if latest is not None
            else recording.source_url
        )
        if not source_url:
            raise ValueError(f"recording {recording.id} has no source to run")
        task = Task(
            id=task_id or uuid.uuid4(),
            user_id=recording.user_id,
            recording_id=recording.id,
            source_url=source_url,
            # With no run left, the recording's own title: a run titled None
            # would rename a recording whose title is derived, not chosen.
            source_title=latest.source_title if latest is not None else recording.title,
            options=options,
            artifact_dir=recording.artifact_dir,
            status=TaskStatus.queued,
        )
        self.session.add(task)
        await self.session.flush()
        return task

    async def tasks_for_recording(
        self, user_id: uuid.UUID, recording_id: uuid.UUID, *, load_steps: bool = False
    ) -> list[Task]:
        """Every run of a recording, newest first (vts-6ybt). `load_steps`
        eager-loads each run's steps, for a caller that serializes them."""
        stmt = (
            select(Task)
            .where(Task.user_id == user_id, Task.recording_id == recording_id)
            .order_by(Task.created_at.desc(), Task.id.desc())
        )
        if load_steps:
            stmt = stmt.options(selectinload(Task.steps))
        return list((await self.session.scalars(stmt)).all())

    async def latest_task_for_recording(
        self, user_id: uuid.UUID, recording_id: uuid.UUID
    ) -> Task | None:
        """The newest run of a recording, or None (vts-6ybt)."""
        stmt = (
            select(Task)
            .where(Task.user_id == user_id, Task.recording_id == recording_id)
            .order_by(Task.created_at.desc(), Task.id.desc())
            .limit(1)
        )
        return await self.session.scalar(stmt)

    async def newest_runs_for_recordings(
        self, user_id: uuid.UUID, recording_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, tuple[uuid.UUID, TaskStatus, bool]]:
        """(id, status, parked) of each recording's newest run, as
        `latest_task_for_recording` orders them, for a whole page in ONE query.
        `parked`: a failed rerun whose recording shows its base version again
        (`is_parked_rerun_options`). A recording without runs is absent."""
        if not recording_ids:
            return {}
        rows = await self.session.execute(
            select(Task.recording_id, Task.id, Task.status, Task.options)
            .where(Task.user_id == user_id, Task.recording_id.in_(recording_ids))
            .order_by(Task.recording_id, Task.created_at.desc(), Task.id.desc())
            .distinct(Task.recording_id)
        )
        return {
            rec_id: (run_id, status, is_parked_rerun_options(options))
            for rec_id, run_id, status, options in rows.all()
        }

    async def vendor_prompt_id(self, user_id: uuid.UUID) -> uuid.UUID | None:
        """The user's copy of the vendor prompt (`Prompt.is_system`), if made.
        An order names that prompt by this id or as {system, summary}."""
        return await self.session.scalar(
            select(Prompt.id).where(Prompt.user_id == user_id, Prompt.is_system)
        )

    async def unfinished_run_for_recording(
        self, user_id: uuid.UUID, recording_id: uuid.UUID
    ) -> Task | None:
        """The recording's unfinished run (queued, running, waiting, paused,
        awaiting input or failed), or None. At most one exists
        (`uq_tasks_one_unfinished_run`)."""
        stmt = (
            select(Task)
            .where(
                Task.user_id == user_id,
                Task.recording_id == recording_id,
                Task.status.in_(task_status.PROCESSING_STATUSES),
            )
            .limit(1)
        )
        return await self.session.scalar(stmt)

    async def list_tasks_for_user(
        self,
        user_id: uuid.UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Task]:
        stmt = (
            select(Task)
            .options(selectinload(Task.steps))
            .where(Task.user_id == user_id)
            .order_by(Task.created_at.desc())
        )
        if offset:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.scalars(stmt)
        return list(result.all())

    @staticmethod
    def _apply_task_filters(
        stmt,
        *,
        user_id: uuid.UUID,
        q: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        source_type: str | None = None,
        tags: list[str] | None = None,
        tag_match: Literal["all", "any"] = "all",
        persons: list[uuid.UUID] | None = None,
        person_match: Literal["all", "any"] = "all",
    ):
        """Narrow a Task query by search text, creation date, source type and
        the tags and identified people of the task's recording (a task without
        one has neither).

        Shared by the cursor page and the legacy list so the two cannot drift.
        These only NARROW the set — the cursor/order logic is untouched, the
        same contract `status` already follows.
        """
        if q:
            # Escape the LIKE wildcards, otherwise a literal "%" or "_" typed
            # by the user silently becomes a pattern and matches far too much.
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            needle = f"%{escaped}%"
            stmt = stmt.where(
                or_(
                    Task.source_title.ilike(needle, escape="\\"),
                    Task.source_url.ilike(needle, escape="\\"),
                )
            )
        if created_from is not None:
            stmt = stmt.where(Task.created_at >= created_from)
        if created_to is not None:
            stmt = stmt.where(Task.created_at <= created_to)
        if source_type == "file":
            # Uploads are recorded as file://<name>; everything else is a URL
            # the pipeline downloads. There is no separate column for this —
            # the prefix is what the rest of the codebase keys on too.
            stmt = stmt.where(Task.source_url.startswith("file://"))
        elif source_type == "url":
            stmt = stmt.where(~Task.source_url.startswith("file://"))
        if tags:
            stmt = stmt.where(
                _tag_clause(tags, tag_match, lambda rec: _run_of(rec, Task))
            )
        if persons:
            stmt = stmt.where(
                _is_run_of_any(_recordings_featuring(user_id, persons, person_match))
            )
        return stmt

    async def list_tasks_page(
        self,
        user_id: uuid.UUID,
        *,
        before: tuple[datetime, uuid.UUID] | None = None,
        after: tuple[datetime, uuid.UUID] | None = None,
        order: str = "desc",
        limit: int,
        status: TaskStatus | None = None,
        q: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        source_type: str | None = None,
        tags: list[str] | None = None,
        tag_match: Literal["all", "any"] = "all",
        persons: list[uuid.UUID] | None = None,
        person_match: Literal["all", "any"] = "all",
        recording_ids: list[uuid.UUID] | None = None,
        exclude_recording_ids: list[uuid.UUID] | None = None,
        processing: bool = False,
    ) -> list[Task]:
        """Cursor page of a user's tasks within the open interval
        ``after < (created_at, id) < before`` (either bound optional), with an
        optional ``status`` filter.

        Ordered by the composite ``(created_at, id)`` key so equal
        created_at timestamps never cause a skipped or duplicated row.
        ``order`` selects which end ``limit`` cuts from: ``desc`` (newest
        first, for paging downward) or ``asc`` (oldest first, for pulling
        the tasks adjacent to a head cursor). ``status`` and the ``q`` /
        ``created_from`` / ``created_to`` / ``source_type`` filters only
        narrow the set — the cursor/order logic is unchanged.
        """
        key = tuple_(Task.created_at, Task.id)
        stmt = (
            select(Task)
            .options(selectinload(Task.steps))
            .where(Task.user_id == user_id)
        )
        if status is not None:
            stmt = stmt.where(Task.status == status)
        # Membership filters, used by the voice filters: those resolve to a set
        # of recording ids in a separate query because identification lives in
        # match_decisions, which this statement does not join. Every run of a
        # matching recording matches (vts-6ybt).
        stmt = self._apply_recording_membership(stmt, recording_ids, exclude_recording_ids)
        if processing:
            stmt = self._apply_processing(stmt)
        stmt = self._apply_task_filters(
            stmt, user_id=user_id, q=q, created_from=created_from,
            created_to=created_to, source_type=source_type,
            tags=tags, tag_match=tag_match,
            persons=persons, person_match=person_match,
        )
        if before is not None:
            stmt = stmt.where(key < tuple_(*before))
        if after is not None:
            stmt = stmt.where(key > tuple_(*after))
        if order == "asc":
            stmt = stmt.order_by(Task.created_at.asc(), Task.id.asc())
        else:
            stmt = stmt.order_by(Task.created_at.desc(), Task.id.desc())
        stmt = stmt.limit(limit)
        result = await self.session.scalars(stmt)
        return list(result.all())

    @staticmethod
    def _apply_recording_membership(
        stmt,
        recording_ids: list[uuid.UUID] | None,
        exclude_recording_ids: list[uuid.UUID] | None,
    ):
        """Keep the runs of `recording_ids`, drop those of `exclude_recording_ids`.

        `recording_ids=[]` keeps nothing. A run without a recording is never
        in an excluded recording, so it stays.
        """
        if recording_ids is not None:
            stmt = stmt.where(_is_run_of_any(recording_ids))
        if exclude_recording_ids:
            stmt = stmt.where(~_is_run_of_any(exclude_recording_ids))
        return stmt

    @staticmethod
    def _apply_processing(stmt):
        """Narrow a task statement to the Processing set (vts-6ybt): runs in a
        Processing status that belong to a recording. A legacy task without a
        recording has no page to open, so it would be a dead row; it stays
        reachable through the unfiltered list."""
        return stmt.where(
            Task.status.in_(task_status.PROCESSING_STATUSES),
            Task.recording_id.is_not(None),
            # No "newer run exists" test: uq_tasks_one_unfinished_run guarantees
            # one unfinished run per recording.
        )

    async def count_tasks_page(
        self,
        user_id: uuid.UUID,
        *,
        status: TaskStatus | None = None,
        q: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        source_type: str | None = None,
        tags: list[str] | None = None,
        tag_match: Literal["all", "any"] = "all",
        persons: list[uuid.UUID] | None = None,
        person_match: Literal["all", "any"] = "all",
        recording_ids: list[uuid.UUID] | None = None,
        exclude_recording_ids: list[uuid.UUID] | None = None,
        processing: bool = False,
    ) -> int:
        """How many of the user's tasks match these filters, ignoring paging.

        Deliberately shares ``_apply_task_filters`` with ``list_tasks_page`` so
        the count can never disagree with the list it labels: a second hand-written
        WHERE clause is exactly how a "showing 20 of 17" bug happens.
        No cursor and no limit — that is the point.
        """
        stmt = select(func.count()).select_from(Task).where(Task.user_id == user_id)
        # Every narrowing list_tasks_page applies must be applied here too, or
        # the count describes a different set than the page it labels — the
        # "showing 20 of 17" bug this method's own docstring warns about.
        if status is not None:
            stmt = stmt.where(Task.status == status)
        stmt = self._apply_recording_membership(stmt, recording_ids, exclude_recording_ids)
        if processing:
            stmt = self._apply_processing(stmt)
        stmt = self._apply_task_filters(
            stmt, user_id=user_id, q=q, created_from=created_from,
            created_to=created_to, source_type=source_type,
            tags=tags, tag_match=tag_match,
            persons=persons, person_match=person_match,
        )
        return int((await self.session.scalar(stmt)) or 0)

    async def list_tasks_for_user_filtered(
        self,
        user_id: uuid.UUID,
        *,
        status: TaskStatus | None = None,
        limit: int = 20,
        sort: str = "updated_at",
        order: str = "desc",
    ) -> list[Task]:
        """List tasks owned by user_id with optional status filter and explicit sort.

        sort: one of "created_at" | "updated_at" | "title" (where title sorts by source_title).
        order: "asc" | "desc".
        """
        sort_columns = {
            "created_at": Task.created_at,
            "updated_at": Task.updated_at,
            "title": Task.source_title,
        }
        column = sort_columns.get(sort)
        if column is None:
            raise ValueError(f"unsupported sort: {sort}")
        ordering = column.desc() if order == "desc" else column.asc()
        stmt = (
            select(Task)
            .where(Task.user_id == user_id)
        )
        if status is not None:
            stmt = stmt.where(Task.status == status)
        stmt = stmt.order_by(ordering).limit(limit)
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def list_task_ids_for_statuses(self, statuses: list[TaskStatus]) -> list[uuid.UUID]:
        stmt = select(Task.id).where(Task.status.in_(statuses)).order_by(Task.created_at.asc(), Task.id.asc())
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def task_ids_in(self, task_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Which of these ids exist as tasks, in ANY status (archived included).

        Used by the abandoned-upload sweep to prove a directory is not a real
        task's artifacts before deleting it.
        """
        if not task_ids:
            return set()
        result = await self.session.scalars(select(Task.id).where(Task.id.in_(task_ids)))
        return set(result.all())

    async def get_global_queue_positions(self) -> dict[uuid.UUID, int]:
        stmt = select(Task.id).where(Task.status == TaskStatus.queued).order_by(Task.created_at.asc(), Task.id.asc())
        result = await self.session.scalars(stmt)
        queued_ids = list(result.all())
        return {task_id: index for index, task_id in enumerate(queued_ids, start=1)}

    async def dequeue_task(
        self, *, now: datetime | None = None, exclude: Collection[uuid.UUID] = (),
    ) -> uuid.UUID | None:
        """Atomically claim the oldest queued task. Returns its id or None.

        A task whose edit lock has not expired at `now` (default: the current
        time) is skipped: a reprocess dialog is editing it (vts-6ybt). The
        lock is written with the application's clock, so it is judged by the
        same clock rather than the database's `now()`. So are the tasks in
        `exclude`: the worker's own, still finishing.
        """
        now = now or utcnow()
        conditions = [
            Task.status == TaskStatus.queued,
            or_(Task.edit_lock_until.is_(None), Task.edit_lock_until < now),
        ]
        if exclude:
            conditions.append(Task.id.notin_(list(exclude)))
        stmt = (
            select(Task.id)
            .where(*conditions)
            .order_by(Task.created_at.asc(), Task.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        task_id = await self.session.scalar(stmt)
        if task_id is None:
            return None
        await self.session.execute(
            update(Task)
            .where(Task.id == task_id)
            .values(status=TaskStatus.running, updated_at=utcnow()),
        )
        await self.session.flush()
        return task_id

    async def set_task_status_by_id(self, task_id: uuid.UUID, status: TaskStatus) -> None:
        """Update task status by id without loading the full task object."""
        await self.session.execute(
            update(Task)
            .where(Task.id == task_id)
            .values(status=status, updated_at=utcnow()),
        )
        await self._sync_recording_state(task_id, status)
        await self.session.flush()

    async def _sync_recording_state(self, task_id: uuid.UUID, status: TaskStatus) -> None:
        """Move the task's recording to the state this status implies (vts-lzad).

        No-op for statuses with no mapping (paused/waiting keep what the recording
        had; archived only closes a still-processing one) and when the task has no
        recording (never created, or deleted).

        Only the NEWEST run of a recording (by created_at, then id) changes its
        state: an older run's late status (archived, cancelled, ...) is ignored,
        so it cannot relabel a newer run's results.
        """
        state = state_for_status(status)
        if status != TaskStatus.archived and state is None:
            return
        if state == RecordingState.incomplete:
            # A rerun that fails or is cancelled does not leave the recording
            # incomplete: the previous version is restored, and the state comes
            # back with it (vts.services.reprocess.on_rerun_failed /
            # on_rerun_deleted). Until then the recording stays as it was.
            options = await self.session.scalar(select(Task.options).where(Task.id == task_id))
            if is_rerun_options(options):
                return
        # Only the recording's NEWEST run moves its state (vts-6ybt): that run
        # is the one writing the recording's content, and an older run's late
        # status (archived, cancelled) must not relabel a newer run's results.
        rec = aliased(Recording)
        run = aliased(Task)
        newer = aliased(Task)
        recording_of_newest_run = (
            select(rec.id)
            .join(run, _run_of(rec, run))
            .where(run.id == task_id)
            .where(
                ~exists().where(
                    newer.recording_id == rec.id,
                    tuple_(newer.created_at, newer.id) > tuple_(run.created_at, run.id),
                )
            )
        )
        if status == TaskStatus.archived:
            # Archived has no state of its own (the mapping stays pure), but a
            # task archived from awaiting_input never gets another status, so
            # its recording would stay `processing` forever. Finished states
            # are left alone.
            await self.session.execute(
                update(Recording)
                .where(
                    Recording.id.in_(recording_of_newest_run),
                    Recording.state == RecordingState.processing,
                )
                .values(state=RecordingState.incomplete)
                .execution_options(synchronize_session="fetch")
            )
            return
        values: dict[str, Any] = {"state": state}
        if state == RecordingState.complete:
            # A finished recording must be reachable: a download-only run has
            # no text, so nothing else would ever list it.
            values["listed_at"] = func.coalesce(Recording.listed_at, func.now())
        await self.session.execute(
            update(Recording)
            .where(Recording.id.in_(recording_of_newest_run))
            .values(**values)
            .execution_options(synchronize_session="fetch")
        )

    async def transition_task_status(
        self, task_id: uuid.UUID, from_statuses: list[TaskStatus], to_status: TaskStatus
    ) -> bool:
        """Conditional status UPDATE; returns True iff a row changed.

        Used as a race guard: only flips status when the task is still in one
        of `from_statuses`, so a task the API just canceled/paused is never
        overwritten to waiting/running.
        """
        result = await self.session.execute(
            update(Task)
            .where(Task.id == task_id, Task.status.in_(from_statuses))
            .values(status=to_status, updated_at=utcnow())
        )
        await self.session.flush()
        return bool(result.rowcount)

    async def recording_id_of_task(self, task_id: uuid.UUID) -> uuid.UUID | None:
        """The recording a run belongs to; None for a legacy task without one
        (or a task that is gone)."""
        return await self.session.scalar(select(Task.recording_id).where(Task.id == task_id))

    async def lock_task(
        self, task_id: uuid.UUID, *, may_be_named: bool = False,
    ) -> Task | None:
        """The task's row, locked until this session's next commit
        (`SELECT … FOR UPDATE`), its columns read afresh over whatever the
        session held. The steps come along: reading afresh resets the loaded
        relation, and a lazy load is not allowed in async code.

        With `may_be_named` (`FOR NO KEY UPDATE`) others may still write rows
        that refer to the task, for a caller that waits for more locks while
        it holds this one. It excludes every other `lock_task` all the same."""
        return await self.session.scalar(
            select(Task)
            .options(selectinload(Task.steps))
            .where(Task.id == task_id)
            .with_for_update(of=Task, key_share=may_be_named)
            .execution_options(populate_existing=True)
        )

    async def lock_recording(self, recording_id: uuid.UUID) -> Recording | None:
        """The recording's row, locked until this session's next commit, its
        columns read afresh over whatever the session held."""
        return await self.session.scalar(
            select(Recording).where(Recording.id == recording_id).with_for_update()
            .execution_options(populate_existing=True)
        )

    async def merge_task_options(
        self, task_id: uuid.UUID, changes: dict[str, Any], *, drop: tuple[str, ...] = (),
    ) -> Task | None:
        """Merge `changes` into the task's options, read afresh under a lock,
        and remove the keys in `drop`. Returns the task, or None when it is
        gone. A writer holding an older copy of the options must come through
        here: writing its copy back would drop what was written since (a
        rerun's lifecycle markers, vts-6ybt)."""
        task = await self.lock_task(task_id)
        if task is None:
            return None
        options = {
            key: value for key, value in (task.options or {}).items() if key not in drop
        }
        task.options = {**options, **changes}  # reassigned, never mutated in place
        await self.session.flush()
        return task

    async def requeue_running_tasks(self) -> list[uuid.UUID]:
        # "Active" set (running/waiting) for recovery/requeue on startup. A run
        # whose delete was requested is not queued again: it is deleted
        # (vts-6ybt).
        stmt = select(Task).where(
            Task.status.in_(list(task_status.ACTIVE_STATUSES)),
            Task.options["delete_requested"].as_string().is_(None),
        )
        result = await self.session.scalars(stmt)
        tasks = list(result.all())
        for task in tasks:
            task.status = TaskStatus.queued
            task.error_message = None
            task.updated_at = utcnow()
        await self.session.flush()
        return [task.id for task in tasks]

    async def get_tasks_for_user(
        self, user_id: uuid.UUID, task_ids: list[uuid.UUID], *, load_steps: bool = False
    ) -> list[Task]:
        stmt = select(Task).where(Task.user_id == user_id, Task.id.in_(task_ids))
        if load_steps:
            stmt = stmt.options(selectinload(Task.steps))
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def get_task_for_user(
        self, user_id: uuid.UUID, task_id: uuid.UUID, *, lock: bool = False
    ) -> Task | None:
        """The task, if it belongs to `user_id`.

        `lock=True` takes a row lock (`SELECT … FOR UPDATE`) held until this
        session's next commit, so two requests editing the same task run one
        after the other instead of interleaving. Only the task row is locked —
        the eager-loaded steps are read normally.
        """
        stmt = (
            select(Task)
            .options(selectinload(Task.steps))
            .where(Task.user_id == user_id, Task.id == task_id)
        )
        if lock:
            stmt = stmt.with_for_update(of=Task)
        return await self.session.scalar(stmt)

    async def get_task_by_id(self, task_id: uuid.UUID) -> Task | None:
        stmt = (
            select(Task)
            .options(selectinload(Task.steps))
            .where(Task.id == task_id)
        )
        return await self.session.scalar(stmt)

    async def set_task_status(
        self, task: Task, status: TaskStatus, error_message: str | None = None
    ) -> None:
        task.status = status
        task.error_message = error_message
        # The awaited step describes a wait, so it ends with the wait (vts-47w6).
        # It used to be written by set_awaiting_input and cleared by nobody, so a
        # task that resumed and finished kept reporting the step it had once
        # paused at — the API then served `completed` alongside
        # `awaiting_step=match_speakers`. The SPA never showed it because every
        # read pairs the step with the status, but the serialized task is a
        # contract other clients read too.
        #
        # set_awaiting_input does not go through here, so re-entering a wait
        # still sets the step normally.
        task.awaiting_step = None
        task.updated_at = utcnow()
        await self.session.flush()
        await self._sync_recording_state(task.id, status)

    async def cancel_run_before_delete(self, task: Task) -> None:
        """Mark a run about to be deleted as canceled, if it is still going.

        A finished run has nothing to cancel and keeps its status. This does
        not touch the recording's state: settling it after an active newest run
        goes is `cancel_and_delete_run`'s job (vts-6ybt).
        """
        if task_status.is_finished(task.status):
            return
        task.status = TaskStatus.canceled
        task.awaiting_step = None
        task.updated_at = utcnow()
        await self.session.flush()

    async def set_awaiting_input(self, task: Task, step: str) -> None:
        task.status = TaskStatus.awaiting_input
        task.awaiting_step = step
        task.updated_at = utcnow()
        await self.session.flush()

    async def set_task_summary_progress(self, task: Task, current: int, total: int) -> None:
        task.summary_progress = {"current": current, "total": total}
        task.updated_at = utcnow()
        await self.session.flush()

    async def upsert_step(self, task_id: uuid.UUID, name: str) -> Step:
        stmt = select(Step).where(Step.task_id == task_id, Step.name == name)
        step = await self.session.scalar(stmt)
        if step:
            return step
        step = Step(task_id=task_id, name=name, status=StepStatus.pending)
        self.session.add(step)
        await self.session.flush()
        return step

    async def set_step_status(
        self,
        step: Step,
        status: StepStatus,
        message: str | None = None,
    ) -> None:
        now = utcnow()
        if status == StepStatus.running:
            step.started_at = now
            step.attempt += 1
        if status in {StepStatus.completed, StepStatus.failed, StepStatus.skipped}:
            step.finished_at = now
        step.status = status
        step.message = message
        await self.session.flush()

    async def add_asr_segment(
        self,
        *,
        recording_id: uuid.UUID,
        task_id: uuid.UUID | None,
        segment_index: int,
        start_sec: float,
        end_sec: float,
        text: str,
        raw_json: dict[str, object],
    ) -> AsrSegment:
        """Write the recording's segment at `segment_index`, or overwrite it.

        The segments are the recording's (vts-6ybt): a later run writing the
        same index replaces the row, and `task_id` then names that run.
        """
        existing = await self.get_recording_segment_by_index(recording_id, segment_index)
        if existing is not None:
            existing.task_id = task_id
            existing.start_sec = start_sec
            existing.end_sec = end_sec
            existing.text = text
            existing.raw_json = raw_json
            existing.payload = decompose_raw_json(raw_json)
            await self.session.flush()
            return existing
        segment = AsrSegment(
            recording_id=recording_id,
            task_id=task_id,
            segment_index=segment_index,
            start_sec=start_sec,
            end_sec=end_sec,
            text=text,
            raw_json=raw_json,
            payload=decompose_raw_json(raw_json),
        )
        self.session.add(segment)
        await self.session.flush()
        return segment

    @staticmethod
    def is_current_run(recording: Recording, task: Task, newest: Task | None) -> bool:
        """Whether the recording's results are this run's to write: see the
        reasons in `upsert_recording_for_task`. `newest` is its newest run."""
        return not is_parked_rerun_options(task.options) and (
            recording.source_task_id is None
            or recording.source_task_id == task.id
            or newest is None
            or newest.id == task.id
        )

    async def upsert_recording_for_task(self, task: Task) -> "Recording":
        """The recording this task produces, created on first call and updated
        after (vts-8w1r).

        A task creates OR UPDATES its recording; re-running one must not
        accumulate copies, which is what the partial unique index on
        source_task_id enforces at the database level.

        `duration_sec` comes from the last ASR segment's end rather than from
        probing the media file: the ASR covers the whole recording, and unlike
        the media (and the probe sidecar sitting next to it) the segments
        survive archiving. `language` follows effective_language's order —
        an explicit choice first, detection second.
        """
        recording = await self.recording_for_task(task.id)
        options = task.options if isinstance(task.options, dict) else {}
        # Normalised, because the pipeline stores whichever spelling its backend
        # produced — "ru" from the ASR sidecar, "russian" from cpp — and a
        # library listing both as separate languages is wrong on its face.
        language = language_code(options.get("language") or options.get("detected_language"))

        if recording is None:
            recording = Recording(
                user_id=task.user_id,
                source_task_id=task.id,
                artifact_dir=task.artifact_dir,
                recorded_at=task.created_at,
                # Created here only when the recording went missing (deleted,
                # or a task older than the recording table): it holds no
                # content yet, and that is what its state is judged from.
                state=initial_state(
                    task.status,
                    transcript_path=None,
                    summary_path=None,
                    prompt_results=[],
                    options=options,
                ),
            )
            self.session.add(recording)
            await self.session.flush()
            # Speaker bindings belong to the recording (vts-0ze3). Ones the
            # task already made while it had none would otherwise point at no
            # recording, and its player and listings would lose the names.
            await self.session.execute(
                update(MatchDecision)
                .where(
                    MatchDecision.source_task_id == task.id,
                    MatchDecision.recording_id.is_(None),
                )
                .values(recording_id=recording.id)
            )

        # The recording follows its newest run: an older run re-indexed later
        # (a voice saved on it, a retry) must not take the recording back, nor
        # write its title, language or options over the newest run's
        # (vts-6ybt). With no current run (it was deleted) any run takes it,
        # and the run the pointer already names (after a restore, an older
        # one) keeps writing.
        newest = await self.latest_task_for_recording(recording.user_id, recording.id)
        # A failed rerun whose recording was restored to its previous version
        # is not current, even as the newest run or with the pointer cleared:
        # its re-index must not write over the restored results. A Retry
        # makes it current again.
        current = self.is_current_run(recording, task, newest)
        # A legacy task is linked to the recording it now has.
        task.recording_id = recording.id
        if current:
            recording.source_task_id = task.id
        # A legacy task's own segments come along: left with recording_id
        # NULL, they would be unreadable, and once the task went, unreachable.
        await self.session.execute(
            update(AsrSegment)
            .where(AsrSegment.task_id == task.id, AsrSegment.recording_id.is_(None))
            .values(recording_id=recording.id)
        )

        if not current:
            await self.session.flush()
            return recording

        # The recording's segments, whichever run wrote them: a run that
        # reused them still knows the length (vts-6ybt).
        duration = await self.session.scalar(
            select(func.max(AsrSegment.end_sec)).where(AsrSegment.recording_id == recording.id)
        )

        # A name the user gave the RECORDING is not the task's to overwrite —
        # and this runs on every re-index and at completion, so without the
        # check a chosen name would not survive the next pipeline pass.
        if not recording.title_is_custom:
            recording.title = recording_display_name(task.source_title, task.source_url)
        recording.source_url = task.source_url
        # Content (transcript, summary, prompt results) is not copied: the
        # pipeline writes it to the recording directly (vts-lzad).
        # Never overwrite a known length or language with nothing: the media may
        # already be archived by the time this runs again.
        if duration is not None:
            recording.duration_sec = float(duration)
        if language:
            recording.language = language
        # A fresh dict, reassigned: a JSON column does not see in-place edits.
        recording.options = recording_options_snapshot(options)
        await self.session.flush()
        return recording

    def _apply_recording_filters(
        self,
        stmt: Any,
        user_id: uuid.UUID,
        filters: RecordingFilters,
        *,
        before: tuple[datetime, uuid.UUID] | None = None,
        after: tuple[datetime, uuid.UUID] | None = None,
    ) -> Any:
        """The one place recording filters are expressed.

        Shared by the page query and the count so the two can never disagree,
        and shared by the HTTP endpoint and the MCP tool so a filter added to
        one is not missing from the other — three separate WHERE clauses is
        how the library search came to look only at the loaded page.

        A recording that has never been listed (no text yet) is neither listed
        nor counted: there is nothing in it to open (vts-lzad). It stays
        reachable by id through `get_recording_for_user`, which is
        deliberately not filtered.

        `before` / `after` are strict keyset bounds on `(listed_at, id)`, the
        library order; `count_recordings` never passes them.
        """
        stmt = stmt.where(Recording.listed_at.isnot(None))
        key = tuple_(Recording.listed_at, Recording.id)
        if before is not None:
            stmt = stmt.where(key < tuple_(*before))
        if after is not None:
            stmt = stmt.where(key > tuple_(*after))
        if filters.q:
            stmt = stmt.where(Recording.title.ilike(f"%{filters.q.strip()}%"))
        if filters.created_from is not None:
            stmt = stmt.where(Recording.created_at >= filters.created_from)
        if filters.created_to is not None:
            stmt = stmt.where(Recording.created_at <= filters.created_to)
        # A task id names a RUN; the recording matches when any of its runs
        # is named, not only the one whose results are current (vts-6ybt).
        if filters.task_ids is not None:
            stmt = stmt.where(Recording.id.in_(_recordings_of_runs(filters.task_ids)))
        if filters.recording_ids is not None:
            stmt = stmt.where(Recording.id.in_(filters.recording_ids))
        if filters.exclude_recording_ids:
            stmt = stmt.where(Recording.id.notin_(filters.exclude_recording_ids))
        if filters.tags:
            stmt = stmt.where(
                _tag_clause(filters.tags, filters.tag_match, lambda rec: rec.id == Recording.id)
            )
        if filters.persons:
            stmt = stmt.where(Recording.id.in_(
                _recordings_featuring(user_id, filters.persons, filters.person_match)
            ))
        if filters.only_new:
            stmt = stmt.where(Recording.seen_at.is_(None))
        return stmt

    async def list_recordings(
        self,
        user_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
        *,
        filters: RecordingFilters | None = None,
        before: tuple[datetime, uuid.UUID] | None = None,
        after: tuple[datetime, uuid.UUID] | None = None,
        order: str = "desc",
    ) -> list["Recording"]:
        """A user's recordings in library order (`listed_at`, newest first by
        default), narrowed in the QUERY. `before` / `after` are keyset cursors;
        `order="asc"` pulls the rows next to an `after` cursor.

        Filtering here rather than in the caller is the whole point: a client
        that filters the page it happens to hold reports "not found" for a row
        on the next page.
        """
        stmt = self._apply_recording_filters(
            select(Recording).where(Recording.user_id == user_id),
            user_id, filters or RecordingFilters(), before=before, after=after,
        )
        if order == "asc":
            ordering = (Recording.listed_at.asc(), Recording.id.asc())
        else:
            ordering = (Recording.listed_at.desc(), Recording.id.desc())
        stmt = stmt.order_by(*ordering).limit(limit).offset(offset)
        return list((await self.session.execute(stmt)).scalars().all())

    async def count_recordings(
        self,
        user_id: uuid.UUID,
        *,
        filters: RecordingFilters | None = None,
    ) -> int:
        """How many recordings match, ignoring paging.

        Counting the corpus while listing a filtered page produces "showing 1
        of 3", which is why this takes the same filters.
        """
        stmt = self._apply_recording_filters(
            select(func.count()).select_from(Recording).where(
                Recording.user_id == user_id
            ),
            user_id, filters or RecordingFilters(),
        )
        return int((await self.session.scalar(stmt)) or 0)

    async def get_recording_for_user(
        self, user_id: uuid.UUID, recording_id: uuid.UUID
    ) -> "Recording | None":
        return await self.session.scalar(
            select(Recording).where(
                Recording.id == recording_id, Recording.user_id == user_id
            )
        )

    async def get_recording_segment_by_index(
        self, recording_id: uuid.UUID, segment_index: int
    ) -> AsrSegment | None:
        stmt = select(AsrSegment).where(
            AsrSegment.recording_id == recording_id,
            AsrSegment.segment_index == segment_index,
        )
        return await self.session.scalar(stmt)

    async def get_recording_segments(self, recording_id: uuid.UUID) -> list[AsrSegment]:
        """The recording's ASR segments in order, whichever run wrote them."""
        stmt = (
            select(AsrSegment)
            .where(AsrSegment.recording_id == recording_id)
            .order_by(AsrSegment.segment_index.asc())
        )
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def get_asr_progress_for_tasks(self, task_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
        """Per-RUN ASR progress: the rows each task itself wrote.

        Keyed by task_id on purpose although the segments belong to the
        recording (vts-6ybt): a reprocessing run shows only its own state, so
        a run that has not reached transcription reports nothing rather than
        an earlier run's finished segments.
        """
        if not task_ids:
            return {}
        # Count in SQL. Selecting raw_json to test it for emptiness pulled every
        # ASR payload (word-level timings) across the wire for a task-list page:
        # measured at 25 tasks x 400 segments, ~8.6MB and ~250ms just to produce
        # two integers per task (vts-7q7).
        #
        # raw_json is a `json` column, not `jsonb`, and `json` has no equality
        # operator in Postgres — so emptiness is tested on the text form. The
        # old Python check was `isinstance(raw_json, dict) and bool(raw_json)`,
        # i.e. a non-empty JSON object; '{}' and SQL NULL are the two ways to
        # be not-done, and both are excluded here.
        done_filter = func.count().filter(
            func.cast(AsrSegment.raw_json, Text).notin_(("{}", "null"))
        )
        stmt = (
            select(AsrSegment.task_id, done_filter, func.count())
            .where(AsrSegment.task_id.in_(task_ids))
            .group_by(AsrSegment.task_id)
        )
        result = await self.session.execute(stmt)
        return {task_id: (done, total) for task_id, done, total in result.all()}

    async def clear_asr_for_recording(self, recording_id: uuid.UUID) -> None:
        """Drop the recording's segments before a fresh cut is transcribed.

        All of them, whichever run wrote them: an index the new cut does not
        produce would otherwise survive and be merged into the transcript.
        """
        await self.session.execute(
            delete(AsrSegment).where(AsrSegment.recording_id == recording_id)
        )
        await self.session.flush()

    async def create_api_token(
        self,
        user_id: uuid.UUID,
        name: str,
        token_hash: str,
        prefix: str,
    ) -> ApiToken:
        token = ApiToken(user_id=user_id, name=name, token_hash=token_hash, prefix=prefix)
        self.session.add(token)
        await self.session.flush()
        return token

    async def list_api_tokens(self, user_id: uuid.UUID) -> list[ApiToken]:
        stmt = (
            select(ApiToken)
            .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
            .order_by(ApiToken.created_at.desc())
        )
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def get_active_api_token_by_hash(self, token_hash: str) -> ApiToken | None:
        stmt = select(ApiToken).where(
            ApiToken.token_hash == token_hash, ApiToken.revoked_at.is_(None)
        )
        return await self.session.scalar(stmt)

    async def revoke_api_token(self, user_id: uuid.UUID, token_id: uuid.UUID) -> bool:
        stmt = select(ApiToken).where(
            ApiToken.id == token_id,
            ApiToken.user_id == user_id,
            ApiToken.revoked_at.is_(None),
        )
        token = await self.session.scalar(stmt)
        if token is None:
            return False
        token.revoked_at = utcnow()
        await self.session.flush()
        return True

    async def touch_api_token_last_used(self, token_id: uuid.UUID) -> None:
        stmt = (
            update(ApiToken)
            .where(ApiToken.id == token_id)
            .values(last_used_at=utcnow())
        )
        await self.session.execute(stmt)

    # ------------------------------------------------------------------
    # Prompt CRUD
    # ------------------------------------------------------------------

    async def create_prompt(
        self,
        user_id: uuid.UUID,
        name: str,
        system_prompt: str,
        *,
        is_system: bool = False,
    ) -> Prompt:
        prompt = Prompt(
            user_id=user_id,
            name=name,
            system_prompt=system_prompt,
            is_system=is_system,
            created_at=utcnow(),
            # A prompt the user wrote is edited by definition; a vendor copy
            # has not been touched yet, and NULL is what says so.
            updated_at=None if is_system else utcnow(),
        )
        self.session.add(prompt)
        await self.session.flush()
        return prompt

    async def list_prompts(
        self, user_id: uuid.UUID, *, include_system: bool = True
    ) -> list[Prompt]:
        """This user's prompts, vendor copy included by default.

        The vendor prompt is not a separate kind of thing: it is a row in the
        user's own table flagged `is_system` (see Prompt.is_system). Callers
        that already list the built-in prompts from the registry must pass
        `include_system=False`, or the same artifact appears twice under two
        names — once as the built-in and once as the user's copy of it.
        """
        stmt = (
            select(Prompt)
            .where(Prompt.user_id == user_id)
            .order_by(Prompt.created_at.desc())
        )
        if not include_system:
            stmt = stmt.where(Prompt.is_system.is_(False))
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def get_prompt(self, user_id: uuid.UUID, prompt_id: uuid.UUID) -> Prompt | None:
        stmt = select(Prompt).where(Prompt.id == prompt_id, Prompt.user_id == user_id)
        return await self.session.scalar(stmt)

    async def update_prompt(
        self,
        user_id: uuid.UUID,
        prompt_id: uuid.UUID,
        *,
        name: str | None,
        system_prompt: str | None,
    ) -> Prompt | None:
        prompt = await self.get_prompt(user_id, prompt_id)
        if prompt is None:
            return None
        if name is not None:
            prompt.name = name
        if system_prompt is not None:
            prompt.system_prompt = system_prompt
        prompt.updated_at = utcnow()
        await self.session.flush()
        return prompt

    async def delete_prompt(self, user_id: uuid.UUID, prompt_id: uuid.UUID) -> bool:
        prompt = await self.get_prompt(user_id, prompt_id)
        if prompt is None:
            return False
        await self.session.delete(prompt)
        await self.session.flush()
        return True

    async def set_task_prompt_results(self, task: Task, prompt_results: list[dict]) -> None:
        """Replace the prompt-result index of the task's recording.

        Copies the entries, so later changes to the caller's dicts do not leak
        in, and reassigns the JSON column rather than mutating it.
        """
        task.updated_at = utcnow()
        recording = await self.recording_for_task(task.id)
        if recording is not None:
            recording.prompt_results = [dict(e) for e in prompt_results if isinstance(e, dict)]
        await self.session.flush()

    # ------------------------------------------------------------------
    # Recording content (vts-lzad)
    #
    # The recording owns its content fields and is the only place they are
    # written (stage 3). A task without a recording (deleted mid-run) has
    # nowhere to put content: these setters never raise and never create one.
    # ------------------------------------------------------------------

    async def recording_for_task(self, task_id: uuid.UUID) -> Recording | None:
        """The recording this run belongs to, whether or not its results are
        the current ones (vts-6ybt). The one rule for "the recording of a run"
        (`_run_of`): by `tasks.recording_id`, and for a legacy task without the
        link through the recording whose `source_task_id` names it."""
        return await self.session.scalar(
            select(Recording)
            .join(Task, _run_of(Recording, Task))
            .where(Task.id == task_id)
        )

    async def recording_for_user_task(
        self, user_id: uuid.UUID, task_id: uuid.UUID
    ) -> Recording | None:
        """The recording a run of this user belongs to, listed or not.

        Unlike the library listing this does not skip unlisted recordings: a
        queued task already has one, and the recording page opens it by the
        task id before any text exists (vts-0ze3)."""
        return await self.session.scalar(
            select(Recording)
            .join(Task, _run_of(Recording, Task))
            .where(Task.id == task_id, Recording.user_id == user_id)
        )

    async def recordings_for_tasks(
        self, task_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, Recording]:
        """The recordings of a page of tasks, keyed by task id — one query.

        Two runs of one recording on the page both map to it."""
        if not task_ids:
            return {}
        rows = await self.session.execute(
            select(Task.id, Recording)
            .join(Recording, _run_of(Recording, Task))
            .where(Task.id.in_(task_ids))
        )
        return {task_id: recording for task_id, recording in rows.all()}

    async def mark_recording_seen(self, recording: "Recording") -> bool:
        """Stamp `seen_at` the first time the owner opens a finished recording.

        A recording still processing is not marked: there is nothing to have
        seen yet. Nor is one whose newest run is still in Processing — failed
        included: a failed run waits for Retry, and the result its retry
        brings must reach the Library New. Returns whether it is seen
        afterwards.

        One UPDATE that sets `updated_at` to itself: opening a recording does
        not change it, and the column's `onupdate` would otherwise stamp it.
        COALESCE keeps a stamp a concurrent open wrote first.
        """
        if recording.seen_at is None and recording.state != RecordingState.processing:
            newest = await self.latest_task_for_recording(recording.user_id, recording.id)
            if newest is not None and task_status.in_processing(TaskStatus(newest.status)):
                return False
            seen_at = await self.session.scalar(
                update(Recording)
                .where(Recording.id == recording.id)
                .values(
                    seen_at=func.coalesce(Recording.seen_at, utcnow()),
                    updated_at=Recording.updated_at,
                )
                .returning(Recording.seen_at)
                .execution_options(synchronize_session=False)
            )
            # The row holds it now; the loaded object is told, not changed.
            set_committed_value(recording, "seen_at", seen_at)
        return recording.seen_at is not None

    @staticmethod
    def mark_recording_new(recording: "Recording") -> None:
        """Make the recording New again. Stage 3 calls it when a reprocessing
        run completes, so the changed results are noticed."""
        recording.seen_at = None

    @staticmethod
    def ensure_listed(recording: "Recording") -> None:
        """Stamp `listed_at` when it is still NULL; touch nothing else."""
        if recording.listed_at is None:
            recording.listed_at = utcnow()

    def list_partial_recording(self, recording: "Recording") -> None:
        """A cancelled run left text behind: list the recording as incomplete
        rather than let it vanish (spec cancel case 2)."""
        self.ensure_listed(recording)
        recording.state = RecordingState.incomplete

    @staticmethod
    def _mark_listed(recording: "Recording") -> None:
        """Stamp `listed_at` the first time the recording has text; never again."""
        if recording.transcript_path is not None and recording.listed_at is None:
            recording.listed_at = utcnow()

    async def set_task_content(
        self,
        task: Task,
        *,
        transcript_path: str | None | object = UNSET,
        summary_path: str | None | object = UNSET,
        redacted_path: str | None | object = UNSET,
    ) -> None:
        """Write the given content paths to the task's recording.

        Fields left at UNSET are untouched; an explicit None clears.

        The task's row is locked first: a flush alone writes the recording
        before the task, the reverse of the order every other writer locks
        the two in (vts-6ybt).
        """
        await self.session.execute(select(Task.id).where(Task.id == task.id).with_for_update())
        recording = await self.recording_for_task(task.id)
        if recording is not None:
            if transcript_path is not UNSET:
                recording.transcript_path = transcript_path
                self._mark_listed(recording)
            if summary_path is not UNSET:
                recording.summary_path = summary_path
            if redacted_path is not UNSET:
                recording.redacted_path = redacted_path
        task.updated_at = utcnow()
        await self.session.flush()

    async def set_detected_language(self, task: Task, language: str, confidence: float) -> None:
        """The detection is the pipeline's runtime input (task options) and
        the recording's language (normalised code)."""
        # Merged into the row read afresh under a lock: the caller's copy of
        # the options may predate a rerun's lifecycle marks (vts-6ybt).
        await self.merge_task_options(task.id, {
            "detected_language": language,
            "detected_language_confidence": float(confidence),
        })
        task.updated_at = utcnow()
        code = language_code(language)
        if code:
            recording = await self.recording_for_task(task.id)
            if recording is not None:
                recording.language = code
        await self.session.flush()

    # ------------------------------------------------------------------
    # Preset CRUD
    # ------------------------------------------------------------------

    async def create_preset(self, user_id: uuid.UUID, name: str, options: dict) -> Preset:
        preset = Preset(user_id=user_id, name=name, options=options)
        self.session.add(preset)
        await self.session.flush()
        return preset

    async def list_presets(self, user_id: uuid.UUID) -> list[Preset]:
        stmt = select(Preset).where(Preset.user_id == user_id).order_by(Preset.created_at.desc())
        return list(await self.session.scalars(stmt))

    async def get_preset(self, user_id: uuid.UUID, preset_id: uuid.UUID) -> Preset | None:
        return await self.session.scalar(
            select(Preset).where(Preset.id == preset_id, Preset.user_id == user_id))

    async def update_preset(self, user_id: uuid.UUID, preset_id: uuid.UUID, *, name: str | None, options: dict | None) -> Preset | None:
        preset = await self.get_preset(user_id, preset_id)
        if preset is None:
            return None
        if name is not None:
            preset.name = name
        if options is not None:
            preset.options = options
        await self.session.flush()
        return preset

    async def get_user_default_preset(self, user_id: uuid.UUID) -> dict | None:
        u = await self.session.scalar(select(User).where(User.id == user_id))
        return u.default_preset if u else None

    async def set_user_default_preset(self, user_id: uuid.UUID, ref: dict | None) -> None:
        u = await self.session.scalar(select(User).where(User.id == user_id))
        if u is not None:
            u.default_preset = ref
            await self.session.flush()

    async def delete_preset(self, user_id: uuid.UUID, preset_id: uuid.UUID) -> bool:
        preset = await self.get_preset(user_id, preset_id)
        if preset is None:
            return False
        u = await self.session.scalar(select(User).where(User.id == user_id))
        if u is not None and u.default_preset == {"source": "user", "id": str(preset_id)}:
            u.default_preset = None
        await self.session.delete(preset)
        await self.session.flush()
        return True

    # ------------------------------------------------------------------
    # DeliveryTarget CRUD
    # ------------------------------------------------------------------

    async def create_delivery_credential(
        self, user_id: uuid.UUID, *, name: str, adapter: str,
        config: dict, secrets_enc: bytes | None,
    ) -> DeliveryCredential:
        credential = DeliveryCredential(
            user_id=user_id, name=name, adapter=adapter,
            config_json=config, secrets_enc=secrets_enc)
        self.session.add(credential)
        await self.session.flush()
        return credential

    async def list_delivery_credentials(self, user_id: uuid.UUID) -> list[DeliveryCredential]:
        stmt = (select(DeliveryCredential)
                .where(DeliveryCredential.user_id == user_id)
                .order_by(DeliveryCredential.created_at.desc()))
        return list(await self.session.scalars(stmt))

    async def get_delivery_credential(
        self, user_id: uuid.UUID, credential_id: uuid.UUID
    ) -> DeliveryCredential | None:
        return await self.session.scalar(
            select(DeliveryCredential).where(
                DeliveryCredential.id == credential_id,
                DeliveryCredential.user_id == user_id))

    async def get_delivery_credential_by_name(
        self, user_id: uuid.UUID, name: str
    ) -> DeliveryCredential | None:
        return await self.session.scalar(
            select(DeliveryCredential).where(
                DeliveryCredential.user_id == user_id,
                DeliveryCredential.name == name))

    async def count_targets_for_credential(
        self, user_id: uuid.UUID, credential_id: uuid.UUID
    ) -> int:
        """How many targets hang off this credential.

        Surfaced to callers so deleting a credential in use can be refused
        with a count instead of an opaque foreign-key error.
        """
        stmt = (select(func.count())
                .select_from(DeliveryTarget)
                .where(DeliveryTarget.user_id == user_id,
                       DeliveryTarget.credential_id == credential_id))
        return int(await self.session.scalar(stmt) or 0)

    async def update_delivery_credential(
        self, user_id: uuid.UUID, credential_id: uuid.UUID, *,
        name: str | None, config: dict | None,
        secrets_enc: bytes | None, clear_secrets: bool,
    ) -> DeliveryCredential | None:
        credential = await self.get_delivery_credential(user_id, credential_id)
        if credential is None:
            return None
        if name is not None:
            credential.name = name
        if config is not None:
            credential.config_json = config
        if clear_secrets:
            credential.secrets_enc = None
        elif secrets_enc is not None:
            credential.secrets_enc = secrets_enc
        await self.session.flush()
        return credential

    async def delete_delivery_credential(
        self, user_id: uuid.UUID, credential_id: uuid.UUID
    ) -> bool:
        credential = await self.get_delivery_credential(user_id, credential_id)
        if credential is None:
            return False
        await self.session.delete(credential)
        await self.session.flush()
        return True

    async def create_delivery_target(
        self, user_id: uuid.UUID, *, name: str, adapter: str,
        credential_id: uuid.UUID, config: dict,
    ) -> DeliveryTarget:
        target = DeliveryTarget(
            user_id=user_id, name=name, adapter=adapter,
            credential_id=credential_id, config_json=config)
        self.session.add(target)
        await self.session.flush()
        return target

    async def list_delivery_targets(self, user_id: uuid.UUID) -> list[DeliveryTarget]:
        stmt = (select(DeliveryTarget)
                .where(DeliveryTarget.user_id == user_id)
                .order_by(DeliveryTarget.created_at.desc()))
        return list(await self.session.scalars(stmt))

    async def get_delivery_target(self, user_id: uuid.UUID, target_id: uuid.UUID) -> DeliveryTarget | None:
        return await self.session.scalar(
            select(DeliveryTarget).where(
                DeliveryTarget.id == target_id, DeliveryTarget.user_id == user_id))

    async def get_delivery_target_by_name(self, user_id: uuid.UUID, name: str) -> DeliveryTarget | None:
        return await self.session.scalar(
            select(DeliveryTarget).where(
                DeliveryTarget.user_id == user_id, DeliveryTarget.name == name))

    async def update_delivery_target(
        self, user_id: uuid.UUID, target_id: uuid.UUID, *,
        name: str | None, config: dict | None,
        credential_id: uuid.UUID | None = None,
    ) -> DeliveryTarget | None:
        target = await self.get_delivery_target(user_id, target_id)
        if target is None:
            return None
        if name is not None:
            target.name = name
        if config is not None:
            target.config_json = config
        if credential_id is not None:
            target.credential_id = credential_id
        await self.session.flush()
        return target

    async def delete_delivery_target(self, user_id: uuid.UUID, target_id: uuid.UUID) -> bool:
        target = await self.get_delivery_target(user_id, target_id)
        if target is None:
            return False
        await self.session.delete(target)
        await self.session.flush()
        return True

    # ------------------------------------------------------------------
    # DeliveryAttempt
    # ------------------------------------------------------------------

    async def create_delivery_attempt(
        self, *, task_id: uuid.UUID, target_id: uuid.UUID | None,
        adapter: str, variant: str, max_attempts: int,
        next_attempt_at: datetime,
    ) -> DeliveryAttempt:
        row = DeliveryAttempt(
            task_id=task_id, target_id=target_id, adapter=adapter, variant=variant,
            status=DeliveryStatus.pending, max_attempts=max_attempts,
            next_attempt_at=next_attempt_at)
        self.session.add(row)
        await self.session.flush()
        return row

    async def claim_due_deliveries(self, now: datetime, limit: int) -> list[DeliveryAttempt]:
        # waiting_adapter rows are claimed too: a parked delivery must wake up and
        # retry once its plugin is back, otherwise it would sit there forever.
        stmt = (select(DeliveryAttempt)
                .where(DeliveryAttempt.status.in_(
                           [DeliveryStatus.pending, DeliveryStatus.waiting_adapter]),
                       DeliveryAttempt.next_attempt_at <= now)
                .order_by(DeliveryAttempt.next_attempt_at)
                .limit(limit)
                .with_for_update(skip_locked=True))
        rows = list(await self.session.scalars(stmt))
        for row in rows:
            row.status = DeliveryStatus.delivering
            row.attempts += 1
        await self.session.flush()
        return rows

    async def record_delivery_result(
        self, attempt_id: uuid.UUID, *, external_id: str | None, external_url: str | None
    ) -> None:
        row = await self.session.get(DeliveryAttempt, attempt_id)
        if row is None:
            return
        row.status = DeliveryStatus.delivered
        row.external_id = external_id
        row.external_url = external_url
        row.last_error = None
        await self.session.flush()

    async def record_delivery_failure(
        self, attempt_id: uuid.UUID, *, last_error: str,
        next_attempt_at: datetime | None, dead: bool,
    ) -> None:
        row = await self.session.get(DeliveryAttempt, attempt_id)
        if row is None:
            return
        row.status = DeliveryStatus.dead if dead else DeliveryStatus.pending
        row.last_error = last_error[:2000]
        row.next_attempt_at = next_attempt_at
        await self.session.flush()

    async def park_delivery_for_adapter(
        self, attempt_id: uuid.UUID, *, next_attempt_at: datetime
    ) -> None:
        """Park a delivery whose adapter is not loaded right now.

        Not a failure: the attempt claim() charged is refunded, so a missing
        plugin can never exhaust max_attempts and kill the delivery. The row
        keeps its intent and leaves on its own once the adapter is back.
        """
        row = await self.session.get(DeliveryAttempt, attempt_id)
        if row is None:
            return
        row.status = DeliveryStatus.waiting_adapter
        row.attempts = max(0, row.attempts - 1)
        row.next_attempt_at = next_attempt_at
        await self.session.flush()

    async def list_deliveries_for_task(self, task_id: uuid.UUID) -> list[DeliveryAttempt]:
        stmt = (select(DeliveryAttempt)
                .where(DeliveryAttempt.task_id == task_id)
                .order_by(DeliveryAttempt.created_at))
        return list(await self.session.scalars(stmt))

    async def list_deliveries_for_tasks(
        self, task_ids: list[uuid.UUID]
    ) -> list[DeliveryAttempt]:
        stmt = (select(DeliveryAttempt)
                .where(DeliveryAttempt.task_id.in_(task_ids))
                .order_by(DeliveryAttempt.created_at))
        return list(await self.session.scalars(stmt))

    async def reap_stuck_deliveries(self, older_than: datetime) -> int:
        stmt = (update(DeliveryAttempt)
                .where(DeliveryAttempt.status == DeliveryStatus.delivering,
                       DeliveryAttempt.updated_at < older_than)
                .values(status=DeliveryStatus.pending))
        result = await self.session.execute(stmt)
        return result.rowcount or 0

    async def reset_delivery_for_retry(
        self, task_id: uuid.UUID, target_id: uuid.UUID | None, now: datetime,
        *, delivery_id: uuid.UUID | None = None,
    ) -> int:
        """Revive the task's failed deliveries: all, those to one target, or
        one. A `delivery_id` of another task matches nothing."""
        # RETRYABLE_STATUSES is the single source of "what retry revives" — it
        # deliberately excludes waiting_adapter, which is not stuck but waiting.
        conds = [DeliveryAttempt.task_id == task_id,
                 DeliveryAttempt.status.in_(sorted(RETRYABLE_STATUSES))]
        if target_id is not None:
            conds.append(DeliveryAttempt.target_id == target_id)
        if delivery_id is not None:
            conds.append(DeliveryAttempt.id == delivery_id)
        stmt = (update(DeliveryAttempt).where(*conds)
                .values(status=DeliveryStatus.pending, next_attempt_at=now))
        result = await self.session.execute(stmt)
        return result.rowcount or 0

    # ------------------------------------------------------------------
    # Speaker registry CRUD
    # ------------------------------------------------------------------

    async def create_speaker(self, user_id: uuid.UUID, name: str) -> Speaker:
        speaker = Speaker(user_id=user_id, name=name)
        self.session.add(speaker)
        await self.session.flush()
        return speaker

    async def list_speakers(self, user_id: uuid.UUID) -> list[Speaker]:
        stmt = select(Speaker).where(Speaker.user_id == user_id).order_by(Speaker.name.asc())
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def get_speaker(self, user_id: uuid.UUID, speaker_id: uuid.UUID) -> Speaker | None:
        stmt = select(Speaker).where(Speaker.id == speaker_id, Speaker.user_id == user_id)
        return await self.session.scalar(stmt)

    async def rename_speaker(self, user_id: uuid.UUID, speaker_id: uuid.UUID, name: str) -> Speaker | None:
        speaker = await self.get_speaker(user_id, speaker_id)
        if speaker is None:
            return None
        speaker.name = name
        await self.session.flush()
        return speaker

    async def delete_speaker(self, user_id: uuid.UUID, speaker_id: uuid.UUID) -> bool:
        speaker = await self.get_speaker(user_id, speaker_id)
        if speaker is None:
            return False
        await self.session.delete(speaker)
        await self.session.flush()
        return True

    async def add_voice_sample(
        self, *, speaker_id: uuid.UUID, embedding: list[float], embedding_model: str,
        audio: bytes, audio_format: str, duration_sec: float,
        source_task_id: uuid.UUID | None,
        source_recording_id: uuid.UUID | None = None,
    ) -> VoiceSample:
        sample = VoiceSample(
            speaker_id=speaker_id, embedding=embedding, embedding_model=embedding_model,
            audio=audio, audio_format=audio_format, duration_sec=duration_sec,
            source_task_id=source_task_id, source_recording_id=source_recording_id,
        )
        self.session.add(sample)
        await self.session.flush()
        return sample

    async def nearest_voice_sample(
        self, speaker_id: uuid.UUID, embedding: list[float], embedding_model: str,
    ) -> tuple[VoiceSample, float] | None:
        """The speaker's fragment closest to `embedding`, with its cosine distance.

        Only fragments of the same embedding model compare; None when the
        speaker has none.
        """
        dist = VoiceSample.embedding.cosine_distance(embedding).label("dist")
        stmt = (
            select(VoiceSample, dist)
            .where(VoiceSample.speaker_id == speaker_id, VoiceSample.embedding_model == embedding_model)
            .order_by(dist.asc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).first()
        return (row[0], float(row[1])) if row is not None else None

    async def list_voice_samples(self, speaker_id: uuid.UUID) -> list[VoiceSample]:
        # audio stays deferred — never loaded here.
        #
        # Newest first (vts-4nx): the registry dialog renders this order, and a
        # person's fragments accumulate over time, so oldest-first buried the
        # freshly recorded one at the bottom of a growing list. Ordered here
        # rather than in the browser so every consumer sees the same order.
        # id is the tiebreaker: samples added in one transaction share a
        # created_at, and without it their relative order is arbitrary.
        stmt = (
            select(VoiceSample)
            .where(VoiceSample.speaker_id == speaker_id)
            .order_by(VoiceSample.created_at.desc(), VoiceSample.id.desc())
        )
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def voice_sample_sources(
        self, sample_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, tuple[uuid.UUID, str | None, str | None, datetime]]:
        """Where each sample came from: sample id -> (recording id, title,
        source_url, date). Samples whose recording is gone are absent.

        The date is when the recording was made, else when it was added —
        the registry shows it beside the name, so it must always exist.
        """
        if not sample_ids:
            return {}
        stmt = (
            select(
                VoiceSample.id, Recording.id, Recording.title, Recording.source_url,
                func.coalesce(Recording.recorded_at, Recording.created_at),
            )
            .join(Recording, Recording.id == VoiceSample.source_recording_id)
            .where(VoiceSample.id.in_(sample_ids))
        )
        return {row[0]: (row[1], row[2], row[3], row[4]) for row in (await self.session.execute(stmt)).all()}

    async def get_voice_sample(self, user_id: uuid.UUID, sample_id: uuid.UUID) -> VoiceSample | None:
        stmt = (
            select(VoiceSample)
            .join(Speaker, VoiceSample.speaker_id == Speaker.id)
            .where(VoiceSample.id == sample_id, Speaker.user_id == user_id)
        )
        return await self.session.scalar(stmt)

    async def delete_voice_sample(self, user_id: uuid.UUID, sample_id: uuid.UUID) -> bool:
        sample = await self.get_voice_sample(user_id, sample_id)
        if sample is None:
            return False
        await self.session.delete(sample)
        await self.session.flush()
        return True

    async def reassign_speaker_samples(
        self, user_id: uuid.UUID, source_id: uuid.UUID, target_id: uuid.UUID,
    ) -> int:
        """Move all of source's voice samples to target. Both must be the user's.

        Returns the number of samples reassigned. Does not touch MatchDecision —
        callers that need decision rewriting (merge) do it separately.
        """
        source = await self.get_speaker(user_id, source_id)
        target = await self.get_speaker(user_id, target_id)
        if source is None or target is None:
            return 0
        result = await self.session.execute(
            update(VoiceSample)
            .where(VoiceSample.speaker_id == source_id)
            .values(speaker_id=target_id)
        )
        await self.session.flush()
        return result.rowcount or 0

    async def move_voice_sample(
        self, user_id: uuid.UUID, sample_id: uuid.UUID, target_speaker_id: uuid.UUID,
    ) -> VoiceSample | None:
        """Reassign one sample to another of the user's speakers. None if not found.

        Deliberately leaves MatchDecision alone: a move says "this fragment was
        filed under the wrong person", not "that past match was wrong", so the
        calibration history must keep pointing where it did.
        """
        sample = await self.get_voice_sample(user_id, sample_id)
        target = await self.get_speaker(user_id, target_speaker_id)
        if sample is None or target is None:
            return None
        sample.speaker_id = target_speaker_id
        await self.session.flush()
        return sample

    async def move_candidates_for_sample(
        self, user_id: uuid.UUID, sample_id: uuid.UUID, limit: int | None = None,
    ) -> list[tuple[Speaker, float | None]]:
        """Destinations for moving `sample_id`, nearest first.

        Every OTHER speaker of this user is a candidate — the current owner is
        excluded (moving a fragment to where it already is means nothing), and a
        speaker with no comparable fragment still appears with distance None
        rather than dropping out: an empty person is a perfectly valid
        destination, and hiding it would make the fragment unmovable there.

        Distance is MIN cosine over the candidate's fragments computed by the
        SAME embedding model as this sample — distances across models are
        meaningless. Ordered NULLS LAST so rankable candidates come first.
        """
        sample = await self.get_voice_sample(user_id, sample_id)
        if sample is None:
            return []
        dist = func.min(
            VoiceSample.embedding.cosine_distance(sample.embedding)
        ).label("dist")
        stmt = (
            select(Speaker, dist)
            .outerjoin(
                VoiceSample,
                (VoiceSample.speaker_id == Speaker.id)
                & (VoiceSample.embedding_model == sample.embedding_model)
                & (VoiceSample.id != sample_id),
            )
            .where(Speaker.user_id == user_id, Speaker.id != sample.speaker_id)
            .group_by(Speaker.id)
            .order_by(dist.asc().nullslast(), Speaker.name.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = await self.session.execute(stmt)
        return [(row[0], None if row[1] is None else float(row[1])) for row in rows.all()]

    async def _latest_names_by_label(
        self, user_id: uuid.UUID, key: Any, keys: list[uuid.UUID],
    ) -> dict[uuid.UUID, dict[str, str]]:
        """Per key (a task or a recording column), label -> current person name.

        The one reduction rule every name reader shares (vts-0ze3): reduce to
        the LATEST decision per (key, label) first — ascending created_at, id
        breaking ties within one transaction — and only then keep the labels
        that decision binds to a person who still exists. Dropping unnamed rows
        before reducing (an INNER join to Speaker) would let an older binding
        outlive a re-save as anonymous or noise. A LEFT join keeps those rows;
        a deleted person reads as unnamed. Keys with no named label are absent.
        """
        if not keys:
            return {}
        stmt = (
            select(key, MatchDecision.speaker_label, Speaker.name)
            .outerjoin(Speaker, MatchDecision.speaker_id == Speaker.id)
            .where(MatchDecision.user_id == user_id, key.in_(keys))
            .order_by(MatchDecision.created_at.asc(), MatchDecision.id.asc())
        )
        latest: dict[uuid.UUID, dict[str, str | None]] = {}
        for k, label, name in (await self.session.execute(stmt)).all():
            latest.setdefault(k, {})[str(label)] = None if name is None else str(name)
        out: dict[uuid.UUID, dict[str, str]] = {}
        for k, labels in latest.items():
            named = {label: name for label, name in labels.items() if name is not None}
            if named:
                out[k] = named
        return out

    @staticmethod
    def _cast_lists(by_label: dict[uuid.UUID, dict[str, str]]) -> dict[uuid.UUID, list[str]]:
        """Label maps -> de-duplicated cast lists: one person may hold several
        labels, and a reader wants the cast, not the label count."""
        return {k: list(dict.fromkeys(labels.values())) for k, labels in by_label.items()}

    async def speakers_by_name(
        self, user_id: uuid.UUID, name: str,
    ) -> list[Speaker]:
        """People whose name contains `name`, case-insensitively.

        Substring rather than exact match: a caller filtering by person has a
        name a human typed or read off a transcript, not an id.
        """
        needle = (name or "").strip()
        if not needle:
            return []
        stmt = select(Speaker).where(
            Speaker.user_id == user_id, Speaker.name.ilike(f"%{needle}%")
        ).order_by(Speaker.name.asc())
        return list((await self.session.execute(stmt)).scalars().all())

    async def diarized_recording_ids(self, user_id: uuid.UUID) -> list[uuid.UUID]:
        """Recordings with at least one label bound to a named person.

        "Diarised" here means IDENTIFIED, not merely split into speakers: a
        recording whose labels were all left anonymous has no names to show
        and no person to filter by, so counting it would make `diarized=True`
        return rows indistinguishable from the ones it excludes. By recording,
        so a rerun and a recording whose runs were deleted count (vts-6ybt).
        """
        now = _current_bindings(user_id).c
        stmt = select(now.recording_id).where(now.speaker_id.isnot(None)).distinct()
        return list((await self.session.scalars(stmt)).all())

    async def recordings_featuring_speaker(
        self, user_id: uuid.UUID, speaker_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        """Recordings where this person is identified — the filter's backing
        set, by recording like `diarized_recording_ids`."""
        stmt = _recordings_featuring(user_id, [speaker_id], "any").distinct()
        return list((await self.session.scalars(stmt)).all())

    async def run_counts_by_speaker(self, user_id: uuid.UUID) -> dict[uuid.UUID, int]:
        """Per person, how many runs the recordings they are identified in have."""
        now = _current_bindings(user_id).c
        stmt = (
            select(now.speaker_id, func.count(func.distinct(Task.id)))
            .join(Task, Task.recording_id == now.recording_id)
            .where(now.speaker_id.isnot(None), Task.user_id == user_id)
            .group_by(now.speaker_id)
        )
        return {sid: int(n) for sid, n in (await self.session.execute(stmt)).all()}

    async def _latest_decisions(
        self, user_id: uuid.UUID, key: Any, value: uuid.UUID,
    ) -> dict[str, dict[str, Any]]:
        """Per-label LATEST decision where `key` (a task or a recording column)
        is `value`: bound speaker_id, that speaker's current name, is_noise.

        LEFT join to Speaker so a decision that left the label anonymous
        (speaker_id NULL) or whose person was deleted still appears — callers
        need to distinguish "decided anonymous" from "no decision at all".
        Latest wins per label via ascending order, the same reduction as
        `_latest_names_by_label`.
        """
        stmt = (
            select(
                MatchDecision.speaker_label,
                MatchDecision.speaker_id,
                Speaker.name,
                MatchDecision.is_noise,
            )
            .outerjoin(Speaker, MatchDecision.speaker_id == Speaker.id)
            .where(MatchDecision.user_id == user_id, key == value)
            .order_by(MatchDecision.created_at.asc(), MatchDecision.id.asc())
        )
        rows = await self.session.execute(stmt)
        latest: dict[str, dict[str, Any]] = {}
        for label, speaker_id, name, is_noise in rows.all():
            latest[str(label)] = {
                # A bound person whose row was deleted (speaker_id set but name
                # None via the LEFT join) reads as unbound — the person is gone.
                "speaker_id": str(speaker_id) if (speaker_id and name is not None) else None,
                "name": str(name) if name is not None else None,
                "is_noise": bool(is_noise),
            }
        return latest

    async def speaker_names_for_recording(
        self, user_id: uuid.UUID, recording_id: uuid.UUID,
    ) -> dict[str, str]:
        """Map speaker_label -> current Speaker.name for this recording.

        The bindings belong to the recording (vts-0ze3), so a recording whose
        task was deleted keeps its names, and a later run reads the names an
        earlier one saved (vts-6ybt). Reduction rule: `_latest_names_by_label`.
        """
        by_recording = await self._latest_names_by_label(
            user_id, MatchDecision.recording_id, [recording_id]
        )
        return by_recording.get(recording_id, {})

    async def speaker_names_for_recordings(
        self, user_id: uuid.UUID, recording_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, list[str]]:
        """Named people per recording, for a whole page in ONE query.

        A de-duplicated cast list per recording, absent when nobody in it is named.
        """
        return self._cast_lists(await self.speaker_labels_for_recordings(
            user_id, recording_ids
        ))

    async def speaker_labels_for_recordings(
        self, user_id: uuid.UUID, recording_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, dict[str, str]]:
        """Per recording, the label -> name map, for a whole page in ONE query.

        For search hits: a chunk belongs to a recording, and its labels must
        still be named after the task that produced it is gone. Pairing by
        LABEL and not by position matters: a chunk records which labels spoke
        in it, and guessing the name from their order would attach the wrong
        person to a quote whenever a passage does not start with speaker 00.
        Reduction rule: `_latest_names_by_label`.
        """
        return await self._latest_names_by_label(
            user_id, MatchDecision.recording_id, recording_ids
        )

    async def decisions_for_recording(
        self, user_id: uuid.UUID, recording_id: uuid.UUID,
    ) -> dict[str, dict[str, Any]]:
        """Per-label LATEST decision for this recording (`_latest_decisions`),
        whichever of its runs saved it.

        Seeds the reopened voice-resolution dialog with what the operator
        actually saved, not the stale auto-match in speaker_matches.json (bug
        #1, vts-552), and is what a re-render names and drops voices by.
        """
        return await self._latest_decisions(user_id, MatchDecision.recording_id, recording_id)

    async def merge_speakers(
        self, user_id: uuid.UUID, source_id: uuid.UUID, target_id: uuid.UUID,
    ) -> bool:
        """Merge source into target: samples + decisions move to target, source deleted.

        Order matters: rewrite decisions BEFORE deleting source, so the source
        delete's SET NULL finds no decisions pointing at it — names survive in old
        tasks. Merge asserts 'same person', so rewriting speaker_id does not distort
        the decisions' calibration (distance/outcome unchanged).
        """
        if source_id == target_id:
            return False
        source = await self.get_speaker(user_id, source_id)
        target = await self.get_speaker(user_id, target_id)
        if source is None or target is None:
            return False
        await self.reassign_speaker_samples(user_id, source_id, target_id)
        await self.session.execute(
            update(MatchDecision)
            .where(MatchDecision.user_id == user_id, MatchDecision.speaker_id == source_id)
            .values(speaker_id=target_id)
        )
        await self.session.delete(source)
        await self.session.flush()
        return True

    async def find_prior_decision_sample(
        self, user_id: uuid.UUID, source_task_id: uuid.UUID, speaker_label: str,
    ) -> tuple[uuid.UUID | None, uuid.UUID | None] | None:
        """Most recent decision this user recorded for (source_task_id, speaker_label).

        Returns (speaker_id, voice_sample_id) from that decision, or None if no
        prior decision exists — used to detect a rebind within the same
        awaiting_input dialog so the fragment it previously added can be rolled
        back. Ordered by created_at desc to pick the latest if resolved more
        than twice.
        """
        stmt = (
            select(MatchDecision.speaker_id, MatchDecision.voice_sample_id)
            .where(
                MatchDecision.user_id == user_id,
                MatchDecision.source_task_id == source_task_id,
                MatchDecision.speaker_label == speaker_label,
            )
            .order_by(MatchDecision.created_at.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return None
        return (row[0], row[1])

    async def recording_id_for_task(self, task_id: uuid.UUID) -> uuid.UUID | None:
        """The id of the recording this task produced, or None for a legacy
        task without one — what `record_decision` takes as `recording_id`."""
        recording = await self.recording_for_task(task_id)
        return recording.id if recording is not None else None

    async def record_decision(
        self, *, user_id: uuid.UUID, source_task_id: uuid.UUID | None, speaker_label: str,
        speaker_id: uuid.UUID | None, voice_sample_id: uuid.UUID | None,
        distance: float | None, embedding_model: str, outcome: str,
        is_noise: bool = False, recording_id: uuid.UUID | None = None,
    ) -> MatchDecision:
        """Store one binding of a voice label.

        `recording_id` is the recording the task produced: the binding belongs
        to it and outlives the task (vts-0ze3). The pipeline writers always pass
        it; None is left for a task without a recording (a legacy row), whose
        decisions `upsert_recording_for_task` attributes once one is created.
        """
        row = MatchDecision(
            user_id=user_id, source_task_id=source_task_id, recording_id=recording_id,
            speaker_label=speaker_label,
            speaker_id=speaker_id, voice_sample_id=voice_sample_id, distance=distance,
            embedding_model=embedding_model, outcome=outcome, is_noise=is_noise,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def nearest_speakers(
        self, user_id: uuid.UUID, embedding: list[float], embedding_model: str,
        limit: int | None = None,
    ) -> list[tuple[Speaker, float]]:
        """User's speakers ranked by their nearest fragment (MIN cosine distance).

        Only samples computed by `embedding_model` count: distances across models
        are meaningless. `<=>` is cosine — smaller is nearer.
        """
        dist = func.min(VoiceSample.embedding.cosine_distance(embedding)).label("dist")
        stmt = (
            select(Speaker, dist)
            .join(VoiceSample, VoiceSample.speaker_id == Speaker.id)
            .where(Speaker.user_id == user_id, VoiceSample.embedding_model == embedding_model)
            .group_by(Speaker.id)
            .order_by(dist.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = await self.session.execute(stmt)
        return [(row[0], float(row[1])) for row in rows.all()]

    async def load_sample_audio(self, user_id: uuid.UUID, sample_id: uuid.UUID) -> tuple[bytes, str] | None:
        stmt = (
            select(VoiceSample)
            .join(Speaker, VoiceSample.speaker_id == Speaker.id)
            .where(VoiceSample.id == sample_id, Speaker.user_id == user_id)
            .options(undefer(VoiceSample.audio))
        )
        sample = await self.session.scalar(stmt)
        if sample is None:
            return None
        return sample.audio, sample.audio_format

    # ------------------------------------------------------------------
    # Per-user step weights (vts-8cm)
    # ------------------------------------------------------------------

    async def step_durations_for_user(self, user_id: uuid.UUID) -> list[StepDuration]:
        stmt = (
            select(Step.name, Step.started_at, Step.finished_at, Task.summary_progress)
            .join(Task, Step.task_id == Task.id)
            .where(
                Task.user_id == user_id,
                Task.status == TaskStatus.completed,
                Step.status == StepStatus.completed,
                Step.started_at.is_not(None),
                Step.finished_at.is_not(None),
            )
        )
        rows: list[StepDuration] = []
        for name, started, finished, summary_progress in await self.session.execute(stmt):
            duration = (finished - started).total_seconds()
            if duration < 0:
                continue
            total = None
            if isinstance(summary_progress, dict):
                raw_total = summary_progress.get("total")
                if isinstance(raw_total, int) and raw_total >= 1:
                    total = raw_total
            rows.append(StepDuration(name, duration, total))
        return rows

    async def recent_step_samples(self, *, limit_per_step: int) -> list[StepSample]:
        """How long the steps of recent runs took, every user's: the newest
        `limit_per_step` of each step, with the length of the recording
        (vts-jc0q). Names carry nothing of a user's: see `PROMPT_STEP`.

        Only a step done whole in its first attempt says how long it takes. A
        later attempt goes on from what the first left, and a step a rerun
        kept has `finished_at` but no start. The time is wall time, so it
        includes what the step waited for the GPU between its parts.
        """
        # Imported here: vts.pipeline imports this module.
        from vts.pipeline.types import DAG_HEAD

        name = case((Step.name.like("finalize:%"), PROMPT_STEP), else_=Step.name)
        ranked = (
            select(
                name.label("name"),
                Step.started_at.label("started_at"),
                Step.finished_at.label("finished_at"),
                Recording.duration_sec.label("audio_sec"),
                func.row_number().over(
                    partition_by=name, order_by=Step.finished_at.desc()
                ).label("place"),
            )
            .join(Task, Step.task_id == Task.id)
            .outerjoin(Recording, Task.recording_id == Recording.id)
            .where(
                Task.status == TaskStatus.completed,
                Step.status == StepStatus.completed,
                Step.attempt == 1,
                Step.finished_at >= Step.started_at,
                name.in_([*DAG_HEAD, PROMPT_STEP]),
                # Not asked for, the step ends at once.
                or_(
                    Step.name != "diarize",
                    func.lower(Task.options["diarize"].as_string()).in_(("true", "1", "yes", "on")),
                ),
                # An uploaded file is there already.
                or_(Step.name != "download", Task.source_url.not_like("file://%")),
                # Too short a recording measures the step's fixed cost.
                or_(name.not_in(SCALED_STEPS), Recording.duration_sec >= _MIN_MEASURED_AUDIO_SEC),
            )
            .subquery()
        )
        rows = await self.session.execute(
            select(ranked.c.name, ranked.c.started_at, ranked.c.finished_at, ranked.c.audio_sec)
            .where(ranked.c.place <= limit_per_step)
        )
        return [
            StepSample(name, (finished - started).total_seconds(), audio)
            for name, started, finished, audio in rows
        ]

    async def upsert_user_step_weights(
        self,
        user_id: uuid.UUID,
        weights: dict,
        final_summary_fallback: float | None,
        computed_at: datetime,
        sample_counts: dict,
    ) -> UserStepWeights:
        row = await self.get_user_step_weights(user_id)
        if row is None:
            row = UserStepWeights(user_id=user_id)
            self.session.add(row)
        row.weights = weights
        row.final_summary_fallback = final_summary_fallback
        row.computed_at = computed_at
        row.sample_counts = sample_counts
        await self.session.flush()
        return row

    async def get_user_step_weights(self, user_id: uuid.UUID) -> UserStepWeights | None:
        return await self.session.scalar(
            select(UserStepWeights).where(UserStepWeights.user_id == user_id)
        )

    async def users_with_completed_tasks(self) -> list[uuid.UUID]:
        stmt = (
            select(Task.user_id)
            .where(Task.status == TaskStatus.completed)
            .distinct()
        )
        return list(await self.session.scalars(stmt))

    # ------------------------------------------------------------------
    # Tags (vts-qwcj)
    # ------------------------------------------------------------------

    async def list_tags(self, user_id: uuid.UUID) -> list[tuple[Tag, int]]:
        """Every tag of the user with how many recordings carry it.

        Counts all linked recordings, listed or not: a tag's count is about the
        tag, and an unlisted recording still holds the link.
        """
        stmt = (
            select(Tag, func.count(RecordingTag.recording_id))
            .outerjoin(RecordingTag, RecordingTag.tag_id == Tag.id)
            .where(Tag.user_id == user_id)
            .group_by(Tag.id)
            .order_by(Tag.name_key)
        )
        return [(tag, int(n)) for tag, n in (await self.session.execute(stmt)).all()]

    async def create_tag(self, user_id: uuid.UUID, name: str) -> Tag:
        name = normalize_tag_name(name)
        key = name.casefold()
        if await self._tag_by_key(user_id, key) is not None:
            raise TagExists(name)
        tag = Tag(user_id=user_id, name=name, name_key=key)
        async with self._unique_tag_write(name):
            self.session.add(tag)
        return tag

    async def rename_tag(self, user_id: uuid.UUID, tag_id: uuid.UUID, name: str) -> Tag | None:
        tag = await self.session.scalar(
            select(Tag).where(Tag.id == tag_id, Tag.user_id == user_id)
        )
        if tag is None:
            return None
        name = normalize_tag_name(name)
        key = name.casefold()
        if key != tag.name_key and await self._tag_by_key(user_id, key) is not None:
            raise TagExists(name)
        async with self._unique_tag_write(name):
            tag.name = name
            tag.name_key = key
        return tag

    async def delete_tag(self, user_id: uuid.UUID, tag_id: uuid.UUID) -> int | None:
        """Delete the tag; returns how many recordings it was unlinked from."""
        tag = await self.session.scalar(
            select(Tag).where(Tag.id == tag_id, Tag.user_id == user_id)
        )
        if tag is None:
            return None
        unlinked = await self.session.scalar(
            select(func.count()).select_from(RecordingTag).where(RecordingTag.tag_id == tag_id)
        )
        await self.session.execute(delete(Tag).where(Tag.id == tag_id))
        await self.session.flush()
        return int(unlinked or 0)

    async def resolve_tags(
        self, user_id: uuid.UUID, names: list[str], *, create: bool
    ) -> list[Tag]:
        """The user's tags for these names (by key), in the order given.

        Unknown names are created when `create`, otherwise skipped.
        """
        wanted = dedupe_names(names)
        if not wanted:
            return []
        keys = [n.casefold() for n in wanted]
        if create:
            # DO NOTHING rather than check-then-insert: two requests creating
            # the same tag race, and one of them must not fail on the unique key.
            await self.session.execute(
                pg_insert(Tag)
                .values([
                    {"id": uuid.uuid4(), "user_id": user_id, "name": n,
                     "name_key": n.casefold(), "created_at": datetime.now(timezone.utc)}
                    for n in wanted
                ])
                .on_conflict_do_nothing(index_elements=["user_id", "name_key"])
            )
        rows = await self.session.scalars(
            select(Tag).where(Tag.user_id == user_id, Tag.name_key.in_(keys))
        )
        by_key = {t.name_key: t for t in rows}
        return [by_key[k] for k in keys if k in by_key]

    async def set_recording_tags(self, recording: Recording, names: list[str]) -> list[Tag]:
        """Replace the recording's tag set; names that do not exist are created."""
        tags = await self.resolve_tags(recording.user_id, names, create=True)
        wanted = {t.id for t in tags}
        await self.session.execute(
            delete(RecordingTag).where(
                RecordingTag.recording_id == recording.id,
                RecordingTag.tag_id.not_in(wanted) if wanted else sa_true(),
            )
        )
        await self._link(recording.id, wanted)
        return sorted(tags, key=lambda t: t.name_key)

    async def change_recording_tags(
        self, recording: Recording, add: list[str], remove: list[str]
    ) -> list[Tag]:
        """Add and remove tags without touching the others.

        `add` creates missing tags; `remove` matches by key and ignores names
        the user has no tag for.
        """
        added = await self.resolve_tags(recording.user_id, add, create=True)
        await self._link(recording.id, {t.id for t in added})
        # Removal is lenient: a stored tag whose name would not pass today's
        # validation (older data) must stay removable, so a name that fails
        # normalisation is matched against stored names exactly instead.
        valid: list[str] = []
        odd: list[str] = []
        for raw in remove:
            try:
                normalize_tag_name(raw)
                valid.append(raw)
            except TagNameError:
                # A NUL can never be stored, and Postgres rejects it in a query.
                if "\x00" not in raw:
                    odd.append(raw)
        removed = await self.resolve_tags(recording.user_id, valid, create=False)
        removed_ids = {t.id for t in removed}
        if odd:
            removed_ids |= set(
                (await self.session.scalars(
                    select(Tag.id).where(Tag.user_id == recording.user_id, Tag.name.in_(odd))
                )).all()
            )
        removed_ids -= {t.id for t in added}
        if removed_ids:
            await self.session.execute(
                delete(RecordingTag).where(
                    RecordingTag.recording_id == recording.id,
                    RecordingTag.tag_id.in_(removed_ids),
                )
            )
        return (await self.tags_for_recordings([recording.id])).get(recording.id, [])

    async def own_tag_ids(self, user_id: uuid.UUID, ids: Iterable[str]) -> set[str]:
        """Which of these ids (strings, as presets store them) are the user's
        existing tags. Malformed ids are simply not among them."""
        parsed: set[uuid.UUID] = set()
        for raw in ids:
            try:
                parsed.add(uuid.UUID(str(raw)))
            except ValueError:
                continue
        if not parsed:
            return set()
        rows = await self.session.scalars(
            select(Tag.id).where(Tag.user_id == user_id, Tag.id.in_(parsed))
        )
        return {str(i) for i in rows}

    async def tags_by_ids(self, user_id: uuid.UUID, ids: Iterable[str]) -> list[Tag]:
        """The user's tags among these ids (strings, as presets store them),
        in the order given; unknown, foreign and malformed ids are skipped."""
        own = await self.own_tag_ids(user_id, ids)
        if not own:
            return []
        rows = await self.session.scalars(
            select(Tag).where(Tag.user_id == user_id, Tag.id.in_([uuid.UUID(i) for i in own]))
        )
        by_id = {str(t.id): t for t in rows}
        return [by_id[i] for i in dict.fromkeys(str(x) for x in ids) if i in by_id]

    async def tags_for_recordings(
        self, recording_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[Tag]]:
        """One query; recordings without tags are absent from the result."""
        if not recording_ids:
            return {}
        stmt = (
            select(RecordingTag.recording_id, Tag)
            .join(Tag, Tag.id == RecordingTag.tag_id)
            .where(RecordingTag.recording_id.in_(recording_ids))
            .order_by(Tag.name_key)
        )
        out: dict[uuid.UUID, list[Tag]] = {}
        for rid, tag in (await self.session.execute(stmt)).all():
            out.setdefault(rid, []).append(tag)
        return out

    @asynccontextmanager
    async def _unique_tag_write(self, name: str):
        """Wrap a tag insert/rename. The savepoint is opened BEFORE the write is
        staged (begin_nested flushes pending state, which must not happen in the
        outer transaction). A unique-key violation, i.e. a concurrent writer won
        the race past our check, becomes TagExists and only the savepoint is
        rolled back, so the outer transaction stays usable."""
        try:
            async with self.session.begin_nested():
                yield
                await self.session.flush()
        except IntegrityError as exc:
            raise TagExists(name) from exc

    async def tag_by_name(self, user_id: uuid.UUID, name: str) -> Tag | None:
        """The user's tag a name resolves to (trimmed, case-insensitive)."""
        return await self._tag_by_key(user_id, normalize_tag_name(name).casefold())

    async def _tag_by_key(self, user_id: uuid.UUID, key: str) -> Tag | None:
        return await self.session.scalar(
            select(Tag).where(Tag.user_id == user_id, Tag.name_key == key)
        )

    async def _link(self, recording_id: uuid.UUID, tag_ids: set[uuid.UUID]) -> None:
        if not tag_ids:
            return
        await self.session.execute(
            pg_insert(RecordingTag)
            .values([{"recording_id": recording_id, "tag_id": t} for t in tag_ids])
            .on_conflict_do_nothing()
        )
