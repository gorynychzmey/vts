from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from vts.api.schemas import DeliveryRef


TaskStatusLiteral = Literal[
    "queued", "running", "waiting", "paused", "completed", "archived", "failed", "canceled",
    "awaiting_input"
]


class ProgressCounts(BaseModel):
    """Discrete progress counts for a pipeline stage."""
    current: int
    total: int


class SubmitVideoResult(BaseModel):
    task_id: uuid.UUID
    status: TaskStatusLiteral
    created_at: datetime


class TaskSummary(BaseModel):
    task_id: uuid.UUID
    status: TaskStatusLiteral
    title: str | None
    url: str
    created_at: datetime
    updated_at: datetime
    # Named people identified in this task's recording, empty when it was not
    # diarised or no label was ever bound to a person. Voices are identified
    # per recording, so every run of it lists the same people. Names, not
    # SPEAKER_NN tags: the tags are an implementation detail no client should
    # have to decode.
    people: list[str] = Field(default_factory=list)
    # The tags of the task's recording: names, sorted by name (case-insensitive).
    tags: list[str] = Field(default_factory=list)


class TaskPage(BaseModel):
    """One page of tasks plus an opaque cursor for the next page."""
    tasks: list[TaskSummary]
    next_cursor: str | None = None
    has_more: bool = False
    total: int = 0


class TaskStatusResult(BaseModel):
    task_id: uuid.UUID
    status: TaskStatusLiteral
    stage: str | None
    progress: ProgressCounts | None
    error: str | None
    updated_at: datetime


class TranscriptResult(BaseModel):
    task_id: uuid.UUID
    variant: Literal["raw", "redacted"]
    content: str
    format: Literal["txt", "json"]


class RecordingInfo(BaseModel):
    """A recording in the library — the lasting object, not the job.

    `source_task_id` is null once the task that produced it has been deleted;
    the recording and its artifacts are unaffected, which is the whole reason
    these tools address recordings rather than tasks.
    """

    id: uuid.UUID
    source_task_id: uuid.UUID | None = None
    title: str | None = None
    duration_sec: float | None = None
    language: str | None = None
    has_transcript: bool = False
    has_summary: bool = False
    has_media: bool = False
    state: Literal["processing", "complete", "incomplete"] = Field(
        default="processing",
        description=(
            "processing = the task is still producing results (text may change); "
            "complete = finished; incomplete = the task failed, was canceled or "
            "archived before finishing, so some results are missing."
        ),
    )
    created_at: datetime
    listed_at: datetime | None = Field(
        default=None,
        description=(
            "When the recording entered the library (got its first text). The "
            "list is ordered by it; pass it back as before_ts/after_ts with id."
        ),
    )
    archived_at: datetime | None = Field(
        default=None,
        description=(
            "When the recording was archived: its media was deleted on purpose "
            "and its text and results kept. Null when it was not archived."
        ),
    )
    # The people named in this recording. Voice identification belongs to the
    # recording (vts-0ze3), so a recording whose task was deleted keeps them.
    people: list[str] = Field(default_factory=list)
    # Tag names, sorted by name (case-insensitive). Empty when untagged.
    tags: list[str] = Field(default_factory=list)


class TagInfo(BaseModel):
    """One of the caller's tags and how many recordings carry it (0 = unused)."""

    id: uuid.UUID
    name: str
    count: int = 0


class RecordingList(BaseModel):
    items: list[RecordingInfo]
    total: int


class TranscriptEntry(BaseModel):
    """One timed line of a transcript.

    Timecodes and the speaker are what make a quote checkable — flat text can
    be read but not cited.
    """

    start_sec: float
    end_sec: float
    text: str
    speaker: str | None = None


class RecordingTranscript(BaseModel):
    """A recording's transcript, optionally windowed around a moment.

    `entries` is empty for a plain-text read; ask for the structured form to
    get them. When `around_sec` was given, only the passage around that second
    is returned — a two-hour transcript fetched to show one quote buries the
    part that mattered.
    """

    recording_id: uuid.UUID
    title: str | None = None
    variant: str
    content: str = ""
    entries: list[TranscriptEntry] = []
    around_sec: float | None = None


class PersonInfo(BaseModel):
    """Someone in the voice registry.

    `task_count` counts the tasks (runs) of the recordings this person is
    identified in. It can be 0 for a real person whose recordings have no task
    left: the identification belongs to the recording, so they are still
    found by `list_recordings(person=...)`.
    """

    id: uuid.UUID
    name: str
    task_count: int = 0
    created_at: datetime | None = None


class PeopleList(BaseModel):
    items: list[PersonInfo]
    total: int


class SearchHit(BaseModel):
    """One passage of a recording that matched a corpus search.

    `recording_id` is the stable identifier to hold on to and to fetch the full
    transcript with later — not the task id, which disappears when a task is
    deleted while the recording remains.
    """

    recording_id: uuid.UUID
    # The task that produced the recording; null once that task is gone (the
    # passage stays citable, and the player then shows the transcript only).
    source_task_id: uuid.UUID | None = None
    title: str | None = None
    text: str
    start_sec: float
    end_sec: float
    speakers: list[str] = []
    score: float
    # Read the passage — via the RECORDING, so it survives the task's deletion.
    transcript_url: str | None = None
    # Open the moment on the player — by recording id too (vts-lzad): media
    # while the task exists, the transcript alone after.
    player_url: str | None = None


class SearchResult(BaseModel):
    """Evidence for a question, never an answer to it.

    VOS-132 is explicit that VTS stays a retrieval server: the reasoning
    belongs to the client. So this returns passages with their positions and
    scores and nothing that resembles a composed reply.

    An empty `hits` means nothing in the corpus is relevant enough — NOT that
    the corpus is empty, and not that the nearest passages were withheld
    arbitrarily. `threshold` is returned so a client can tell those apart, and
    say so to its user rather than inventing an answer from weak matches.

    `total` is how many passages clear the threshold in the whole corpus, not
    how many came back. A client needs both to know whether to ask for more:
    `returned` < `total` means there is more to fetch with `offset`. Guessing
    from a full-looking page is wrong precisely when `total` is a multiple of
    the limit, which is why the count is explicit.
    """

    query: str
    threshold: float
    total: int = 0
    returned: int = 0
    offset: int = 0
    truncated: bool = False
    hits: list[SearchHit]


class PromptInfo(BaseModel):
    """One prompt available to the calling user (system or user-defined)."""
    source: Literal["system", "user"]
    id: str
    name: str
    editable: bool


class PresetInfo(BaseModel):
    """One preset available to the calling user (system or user-defined)."""
    source: Literal["system", "user"]
    id: str
    name: str
    editable: bool
    options: dict


class DeliveryCredentialInfo(BaseModel):
    """One connection to an external system. Secret VALUES are never included."""
    id: str
    name: str
    adapter: str
    config: dict
    secrets: dict[str, dict]  # {key: {"set": bool}} — presence only
    adapter_available: bool
    used_by: int = 0  # how many targets reference this connection


class DeliveryTargetInfo(BaseModel):
    """One delivery target: a destination hanging off a connection.

    Secrets live on the connection (see DeliveryCredentialInfo), not here.
    """
    id: str
    name: str
    adapter: str
    credential_id: str
    config: dict
    adapter_available: bool


class DeliveryStatusInfo(BaseModel):
    """State of one delivery of one task to one target."""
    id: str
    adapter: str
    variant: str
    status: str
    attempts: int
    max_attempts: int
    last_error: str | None
    external_url: str | None
    waiting_for_adapter: bool


class PromptResult(BaseModel):
    """One prompt result — a summary, a memo — of a task or of a recording.

    `task_id` is reference material, not the address: a result is identified by
    the task or recording it was asked of plus its `source:id` ref. It is null
    when the answer came from a RECORDING whose task has since been deleted —
    `Recording.source_task_id` is SET NULL, and the results are snapshotted onto
    the recording precisely so they outlive the job. Declaring it required made
    `get_recording_prompt_result` raise on the one case it exists for (vts-z09b).
    """

    task_id: uuid.UUID | None = None
    source: str
    id: str
    content: str


class WaitResult(BaseModel):
    task_id: uuid.UUID
    status: TaskStatusLiteral
    reached: bool
    stage: str | None
    updated_at: datetime


class ReprocessOptionsIn(BaseModel):
    """The settings `reprocess_recording` may change. Every field is optional:
    what is not given stays as the recording has it. The names are those of
    the web API's `TaskOptionsIn`; `prompts` are "source:id" refs here."""

    language: str | None = Field(
        default=None, description='ISO code such as "en"; null leaves the language to detection.',
    )
    audio_only: bool | None = None
    transcript: bool | None = None
    diarize: bool | None = None
    speaker_no_manual_stop: bool | None = None
    prompts: list[str] | None = Field(
        default=None,
        description='Prompt refs: "system:summary" or "user:<prompt-uuid>" (see list_prompts).',
    )
    delivery: list[DeliveryRef] | None = None
