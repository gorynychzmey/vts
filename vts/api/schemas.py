from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, NamedTuple
from uuid import UUID

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    StrictInt,
    field_serializer,
    field_validator,
    model_validator,
)

from vts.services.public_http import is_public_https_url
from vts.services.reprocess_stages import Stage


class PromptRef(BaseModel):
    source: Literal["system", "user"]
    id: str = Field(min_length=1)


class PromptOut(BaseModel):
    source: str
    id: str
    name: str
    editable: bool
    # True for the user's copy of a vendor prompt: the editor offers "Restore"
    # instead of "Delete" for it.
    is_system: bool = False


class PromptDetailOut(BaseModel):
    source: str
    id: str
    name: str
    system_prompt: str
    editable: bool


class RecordingSpeakerOut(BaseModel):
    label: str  # raw diarization label, e.g. "SPEAKER_00"
    display_label: str  # "Голос 1" / "Speaker 1", numbered as in the transcript
    name: str | None = None  # the bound person's current name; None when unbound
    share: float | None = None  # 0..1 of diarized (or transcript) time
    is_noise: bool = False
    order: int  # first-appearance index; drives the colour


class RecordingSpeakersOut(BaseModel):
    diarized: bool  # False: the page shows no speakers column
    speakers: list[RecordingSpeakerOut] = []


class SystemPromptTextOut(BaseModel):
    system_prompt: str


class PromptCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    system_prompt: str = Field(min_length=1)


class PromptUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    system_prompt: str | None = None

    @model_validator(mode="after")
    def validate_name(self) -> "PromptUpdateRequest":
        # name is optional (None = leave unchanged), but when provided it must
        # be non-empty after trimming — consistent with create's min_length=1.
        if self.name is not None:
            stripped = self.name.strip()
            if not stripped:
                raise ValueError("name must not be blank")
            self.name = stripped
        return self


class PresetRef(BaseModel):
    source: Literal["system", "user"]
    id: str = Field(min_length=1)


class DeliveryRef(BaseModel):
    """A reference to a delivery target by ID, never secrets."""

    deliver_to: str = Field(min_length=1)
    # Not a Literal: besides the three fixed artifacts, `variant` may address
    # a prompt result as "source:id" (vts-as1i). Validated below rather than
    # by the type, so the error names what was wrong.
    variant: str | None = None

    @field_validator("variant")
    @classmethod
    def _validate_variant(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if value in ("raw", "redacted", "summary"):
            return value
        from vts.services.prompt_registry import parse_ref

        try:
            parse_ref(value)
        except ValueError as exc:
            raise ValueError(
                f"variant must be raw/redacted/summary or a prompt ref "
                f"like 'user:<uuid>', got {value!r}"
            ) from exc
        return value


class PresetOptions(BaseModel):
    language: str | None = None
    audio_only: bool = False
    transcript: bool = True
    diarize: bool = False
    # Kept as chosen even while `diarize` is off; it applies when a task does
    # diarize (preset_expand).
    speaker_no_manual_stop: bool = False
    prompts: list[PromptRef] = Field(default_factory=list)
    delivery: list[DeliveryRef] = Field(default_factory=list)
    # Tag ids, not names, so a rename follows. Only the user's existing tags
    # survive a save or a read; system presets never carry any (vts-qwcj).
    tags: list[str] = Field(default_factory=list)


class TagOut(BaseModel):
    id: UUID
    name: str


class TagWithCountOut(TagOut):
    # Recordings linked to the tag, listed in the library or not.
    count: int


class TagNameIn(BaseModel):
    name: str


class TagNamesIn(BaseModel):
    names: list[str]


class TagDeleteOut(BaseModel):
    unlinked: int


class PresetOut(BaseModel):
    source: str
    id: str
    name: str
    options: PresetOptions
    editable: bool


class ProgressWeightsOut(BaseModel):
    # The user's own medians, in seconds: the bar's shares while the timings
    # below cannot say.
    weights: dict[str, float]
    final_summary_fallback: float
    # This server's averages over every user's recent runs (vts-jc0q), by step;
    # all prompt steps count as `summarize_final`. A step without enough runs
    # is in neither map. Long steps, per second of the recording:
    step_seconds_per_audio_second: dict[str, float] = Field(default_factory=dict)
    # The other steps, whatever the length:
    step_seconds: dict[str, float] = Field(default_factory=dict)


class DeliveryOut(BaseModel):
    id: str
    adapter: str
    variant: str
    status: str
    attempts: int
    max_attempts: int
    last_error: str | None
    external_url: str | None
    # True while the row is parked waiting for its plugin to come back. Lets the
    # UI say "waiting for plugin" instead of rendering it as a failure.
    waiting_for_adapter: bool


class DeliveryRetryRequest(BaseModel):
    """Which failed deliveries of the task to try again: all of them, those to
    one destination, or one delivery."""

    target_id: UUID | None = None
    delivery_id: UUID | None = None


class DeliveryAdapterOut(BaseModel):
    """What the UI needs to render forms for one installed adapter.

    The core does not know which fields mean what; the adapter declares its
    schema and which of its fields form the connection, and the UI splits the
    credential form from the target form on that basis (vts-929).
    """

    name: str
    config_schema: dict
    secret_keys: list[str]
    connection_fields: list[str]
    #: Fields whose values the adapter can enumerate from the external system
    #: (contract 1.2). The UI renders these as a picker instead of free text.
    #: Kept out of `config_schema` so that stays standard JSON Schema.
    option_fields: list[str] = Field(default_factory=list)
    #: Whether the adapter implements check_connection, so the UI knows
    #: whether to offer the button at all.
    supports_check: bool = False


class DeliveryCheckOut(BaseModel):
    """Result of testing a connection (vts-6o37)."""

    ok: bool
    #: A CheckOutcome value. The UI maps it to a localised message, so the
    #: server never sends user-facing prose here.
    outcome: str
    #: Optional untranslated context (a status line, an exception message).
    detail: str | None = None


class DeliveryOptionOut(BaseModel):
    """One enumerated choice for a config field: stored value + shown label."""

    value: str
    label: str


class DeliveryOptionsOut(BaseModel):
    options: list[DeliveryOptionOut] = Field(default_factory=list)


class DeliveryVariantOut(BaseModel):
    """One choice for WHICH artifact of a task a target delivers."""

    #: What goes into a target's `default_variant`: a fixed name ("raw",
    #: "redacted", "summary") or a prompt ref ("user:<uuid>").
    value: str
    label: str


class DeliveryAdaptersOut(BaseModel):
    adapters: list[DeliveryAdapterOut]
    # Offered by the CORE, not by any adapter (vts-6fya): which artifact to
    # deliver is the core's decision, and the valid values include the
    # caller's own prompts — something a plugin's static schema could never
    # enumerate. Per-user, so this response must not be cached across users.
    variants: list[DeliveryVariantOut] = Field(default_factory=list)
    # Adapters that were found but refused at load time, name -> reason
    # (vts-9y7). Surfaced so an operator can see WHY a target's plugin is
    # unavailable instead of watching it silently vanish.
    incompatible: dict[str, str] = Field(default_factory=dict)


class DeliveryCredentialCreate(BaseModel):
    """One connection to an external system: endpoint plus secrets (vts-929)."""

    name: str = Field(min_length=1, max_length=255)
    adapter: str = Field(min_length=1, max_length=64)
    config: dict = Field(default_factory=dict)
    secrets: dict[str, str] | None = None


class DeliveryCredentialUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    config: dict | None = None
    secrets: dict[str, str] | None = None
    clear_secrets: bool = False

    @model_validator(mode="after")
    def _validate_name(self) -> "DeliveryCredentialUpdate":
        if self.name is not None and not self.name.strip():
            raise ValueError("name must not be blank")
        self.name = self.name.strip() if self.name is not None else None
        return self


class DeliveryCredentialOut(BaseModel):
    id: str
    name: str
    adapter: str
    config: dict
    # Presence markers only — {"api_token": {"set": true}}. Secret VALUES are
    # write-only and must never appear in a response.
    secrets: dict[str, dict]
    # False when this credential's adapter plugin is not loaded right now.
    adapter_available: bool
    # How many targets reference this credential. Deleting one that is in use
    # is refused, so the count is what makes that refusal actionable.
    used_by: int = 0


class DeliveryTargetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    adapter: str = Field(min_length=1, max_length=64)
    # Mandatory: a target is only ever the per-destination half of a config;
    # the connection always comes from a credential (vts-929).
    credential_id: str = Field(min_length=1)
    config: dict = Field(default_factory=dict)


class DeliveryTargetUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    config: dict | None = None
    credential_id: str | None = None

    @model_validator(mode="after")
    def _validate_name(self) -> "DeliveryTargetUpdate":
        if self.name is not None and not self.name.strip():
            raise ValueError("name must not be blank")
        self.name = self.name.strip() if self.name is not None else None
        return self


class DeliveryTargetOut(BaseModel):
    id: str
    name: str
    adapter: str
    credential_id: str
    config: dict
    # False when this target's adapter plugin is not loaded right now. The target
    # is still listed (settings must survive a plugin being temporarily absent);
    # it simply cannot be picked for a new task until the adapter is back.
    adapter_available: bool


class PresetCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    options: PresetOptions


class PresetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    options: PresetOptions | None = None

    @model_validator(mode="after")
    def _validate_name(self) -> "PresetUpdateRequest":
        if self.name is not None and not self.name.strip():
            raise ValueError("name must not be blank")
        self.name = self.name.strip() if self.name is not None else None
        return self


def _default_prompts() -> list["PromptRef"]:
    return [PromptRef(source="system", id="summary")]


class TaskOptionsIn(BaseModel):
    """The processing settings of a run: what a new task and a reprocess share.

    Judged as a whole by `stage_dependency_error`, which the callers apply to
    the options as they will be stored.
    """

    language: str | None = None
    audio_only: bool = False
    transcript: bool = Field(default=True, validation_alias=AliasChoices("transcript", "do_transcribe"))
    diarize: bool = False
    # Skips the awaiting_input pause in MatchSpeakersStep: read via
    # ctx.task_flag(task_options, "speaker_no_manual_stop", ...) (vts-80i).
    # Meaningless without diarize, same dependency shape as diarize/transcript.
    speaker_no_manual_stop: bool = False
    prompts: list[PromptRef] = Field(default_factory=_default_prompts)
    # Optional delivery destinations, by target name. Validated against the
    # caller's targets (and their adapters' availability) in the endpoint.
    delivery: list[DeliveryRef] = Field(default_factory=list)


class TaskCreateRequest(TaskOptionsIn):
    url: str = Field(min_length=3)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """Reject non-http(s) and internal targets before anything is queued.

        The worker fetches this with yt-dlp from inside the podman network, so
        an unchecked URL is a server-side request primitive (vts-h45).
        """
        from vts.services.source_url import InvalidSourceUrl, validate_source_url

        try:
            return validate_source_url(value)
        except InvalidSourceUrl as exc:
            raise ValueError(str(exc)) from exc
    # Tag names for the recording created with the task; missing ones are
    # created (vts-qwcj).
    tags: list[str] = Field(default_factory=list)
    # A preset to take the options from (vts-xv26). It fills only the fields
    # the request does not set; an explicitly sent field wins even when it
    # equals the default. Expanded by the endpoint, never stored on the task.
    preset: PresetRef | None = None

    @model_validator(mode="after")
    def validate_stage_dependencies(self) -> "TaskCreateRequest":
        # With a preset the request is incomplete: the preset still supplies
        # the fields the caller left out, so judging it now would refuse
        # requests whose merged options are valid. The endpoint checks the
        # merged request instead, which carries no preset (vts-qfru).
        if self.preset is not None:
            return self
        from vts.services.prompt_registry import ref_key

        error = stage_dependency_error(
            transcript=self.transcript,
            diarize=self.diarize,
            speaker_no_manual_stop=self.speaker_no_manual_stop,
            prompts=[ref_key(p.source, p.id) for p in self.prompts],
            delivery_variants=[d.variant for d in self.delivery],
        )
        if error is not None:
            raise ValueError(error)
        return self


class StageRefusal(NamedTuple):
    """A broken stage dependency: a code for a page to translate, and the
    sentence the REST API and the MCP tools answer with."""

    code: str
    text: str


def stage_dependency_error(**options: Any) -> str | None:
    """The sentence of `stage_dependency_refusal`, or None."""
    refusal = stage_dependency_refusal(**options)
    return refusal.text if refusal is not None else None


def stage_dependency_refusal(
    *,
    transcript: bool,
    diarize: bool,
    speaker_no_manual_stop: bool,
    prompts: list[str],
    delivery_variants: list[str | None],
) -> StageRefusal | None:
    """The first broken stage dependency of the EFFECTIVE task options, or None.

    The one copy of these rules, shared by POST /api/tasks and the MCP
    `submit_video`. `prompts` are "source:id" keys. Call it on the options as
    they will be stored — after any preset is expanded.
    """
    if prompts and not transcript:
        return StageRefusal("prompts_need_transcript", "prompts require transcript")
    if any(v == "summary" for v in delivery_variants) and not prompts:
        return StageRefusal(
            "delivery_needs_prompt", "delivery variant 'summary' requires prompts")
    # Delivering a prompt's result requires that prompt to actually run,
    # otherwise the delivery is queued for an artifact nothing will ever
    # produce and only fails much later, at delivery time (vts-as1i).
    selected = set(prompts)
    for variant in delivery_variants:
        variant = variant or ""
        if ":" in variant and variant not in selected:
            return StageRefusal(
                "delivery_needs_prompt",
                f"delivery variant {variant!r} needs that prompt selected",
            )
    if diarize and not transcript:
        return StageRefusal("speakers_need_transcript", "diarize requires transcript")
    if speaker_no_manual_stop and not diarize:
        return StageRefusal(
            "no_stop_needs_speakers", "speaker_no_manual_stop requires diarize")
    return None


class ReprocessRequest(BaseModel):
    """A new run of a finished recording, from `start_stage` on (vts-6ybt)."""

    options: TaskOptionsIn
    start_stage: Stage
    # Deliver again to every target. Off: only targets the recording was not
    # delivered to before get the result.
    resend: bool = True
    # The dialog's edit lock on the recording's unfinished run: required when
    # there is one, which is then edited in place rather than run anew.
    lock_token: UUID | None = None
    # The lock answer's `base`: the settings the dialog was opened on. The edit
    # is refused (409 `settings_changed`) when the run's are others by now.
    base: str | None = None


class ReprocessEditOut(BaseModel):
    """An edit of an unfinished run: applied now, or pending until the
    running step finishes."""

    applied: bool
    pending: bool = False


class ReprocessPreviewRequest(BaseModel):
    options: TaskOptionsIn
    # The dialog's edit lock on the recording's unfinished run, as the start
    # will send it: the preview then answers what that start would.
    lock_token: UUID | None = None


class ReprocessStageOut(BaseModel):
    stage: Stage
    selectable: bool


class ReprocessPreview(BaseModel):
    """What "Start from…" offers for a settings change."""

    first_changed: Stage | None
    stages: list[ReprocessStageOut]
    # The recording's media is gone: only the stages that work from the saved
    # text can be selected.
    media_gone: bool = False
    # Why a start with these settings would be refused: the start's own code
    # (`archived`, `no_media`, `needs_media`, `unknown_prompt`, `lock_required`,
    # `lock_lost`, `being_deleted`, `not_editable`), or a broken stage dependency or a
    # destination that cannot be used, as POST /api/tasks words it.
    error: str | None = None
    # The code of an `error` that is a sentence, for the dialog to translate.
    error_code: str | None = None


class TaskUpdate(BaseModel):
    display_name: str | None = None


class StepOut(BaseModel):
    name: str
    status: str
    attempt: int
    started_at: datetime | None
    finished_at: datetime | None
    message: str | None


class StageProgressOut(BaseModel):
    current: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)


class TaskProgressOut(BaseModel):
    transcribe: StageProgressOut = Field(default_factory=StageProgressOut)
    summary: StageProgressOut = Field(default_factory=StageProgressOut)


class TaskStatsOut(BaseModel):
    processing_seconds: int | None = Field(default=None, ge=0)
    transcript_chars: int | None = Field(default=None, ge=0)
    summary_chars: int | None = Field(default=None, ge=0)
    redacted_chars: int | None = Field(default=None, ge=0)
    media_seconds: int | None = Field(default=None, ge=0)
    # The length of the recording the run works on, once known: the
    # recording's own, the sum of joined files, or the media's.
    recording_seconds: int | None = Field(default=None, ge=0)
    media_bytes: int | None = Field(default=None, ge=0)
    # None means diarization did not run (or its output is unreadable); 0 means
    # it ran and found nobody. The card distinguishes the two — it shows nothing
    # for None rather than a misleading "0 speakers".
    speaker_count: int | None = Field(default=None, ge=0)


class TaskCapabilities(BaseModel):
    """Task-DEPENDENT capabilities (read task.steps/options), so they ship
    per-task. Pure-status flags (pause/resume/archive) are NOT here — they
    are delivered once via GET /api/status-config."""
    can_resolve_speakers: bool = False


class RunDeliveryOut(BaseModel):
    """One delivery of a run as the recording page shows it. No adapter text:
    `error_code` is all a page is told about a failure."""

    id: str
    target_id: str | None
    # None when the destination has been deleted since.
    target_name: str | None
    # What was sent: "raw", "redacted", "summary" or a prompt ref.
    variant: str
    # "sending", "retrying", "waiting", "delivered" or "failed".
    state: str
    error_code: str | None
    external_url: str | None
    # Failed, and its destination is still there to try again.
    retryable: bool


class TaskOut(BaseModel):
    id: UUID
    source_url: str
    source_title: str | None = None
    status: str
    # Which manual-input step a `awaiting_input` task is paused on (currently
    # only "match_speakers"); null otherwise. Drives which dialog "Доработать"
    # opens (vts-80i).
    awaiting_step: str | None = None
    queue_position: int | None = Field(default=None, ge=1)
    queue: str | None = None
    capabilities: TaskCapabilities = Field(default_factory=TaskCapabilities)
    options: dict[str, Any]
    transcript_path: str | None
    summary_path: str | None
    redacted_path: str | None = None
    media_path: str | None = None
    error_message: str | None
    failure_code: str | None
    created_at: datetime
    updated_at: datetime
    steps: list[StepOut]
    progress: TaskProgressOut = Field(default_factory=TaskProgressOut)
    stats: TaskStatsOut = Field(default_factory=TaskStatsOut)
    # The recording's tags, sorted by name (vts-qwcj).
    tags: list[TagOut] = Field(default_factory=list)
    # The recording this task is a run of (vts-6ybt); null for a legacy task.
    # Deleting the task forgets one run; deleting everything goes through
    # this id (DELETE /api/recordings/{recording_id}).
    recording_id: UUID | None = None
    # Speakers still without a name, for a run waiting on the speaker dialog
    # (awaiting_step == "match_speakers"); null for every other run.
    unresolved_voices: int | None = None

    @field_serializer("created_at")
    def _ser_created_at(self, v: datetime) -> str:
        # Fixed-width microseconds so lexicographic string comparison of two
        # same-second timestamps is correct (client isNewerThan / cursor strings).
        # Pydantic's default omits fractional seconds when us==0, which breaks
        # "...56Z" vs "...56.000001Z" ordering (Z > '.'). Force 6 digits.
        return v.isoformat(timespec="microseconds")


class RunOut(TaskOut):
    """A run as its recording lists it: the task, and where it sent its result."""

    deliveries: list[RunDeliveryOut] = Field(default_factory=list)


class TaskCompactOut(BaseModel):
    """Slimmed-down task representation for list views.

    Drops `steps`, `options`, `error_message`, `*_path`. Roughly an order
    of magnitude smaller per task than `TaskOut`, which matters when the
    client has a small response budget (ChatGPT Custom Actions cap at ~30KB).
    """
    id: UUID
    source_url: str
    source_title: str | None = None
    status: str
    awaiting_step: str | None = None
    queue_position: int | None = Field(default=None, ge=1)
    queue: str | None = None
    capabilities: TaskCapabilities = Field(default_factory=TaskCapabilities)
    failure_code: str | None = None
    created_at: datetime
    updated_at: datetime
    progress: TaskProgressOut = Field(default_factory=TaskProgressOut)
    stats: TaskStatsOut = Field(default_factory=TaskStatsOut)
    # The recording's tags, sorted by name (vts-qwcj).
    tags: list[TagOut] = Field(default_factory=list)
    unresolved_voices: int | None = None

    @field_serializer("created_at")
    def _ser_created_at(self, v: datetime) -> str:
        # See TaskOut._ser_created_at: fixed-width microseconds keep
        # lexicographic string ordering of created_at consistent with
        # chronological ordering (VOS-84 pagination/banner cursors).
        return v.isoformat(timespec="microseconds")


class TaskIdsRequest(BaseModel):
    task_ids: list[UUID] = Field(min_length=1, max_length=100)


class EditLockOut(BaseModel):
    """The reprocess dialog's lock on an unfinished run (vts-6ybt), and what
    the dialog shows. The token is returned to its holder only, here."""

    token: UUID
    expires_at: datetime
    mode: Literal["queued", "paused", "running"]
    # The settings the run will have: its own, with the edit that waits for
    # the running step (an earlier Start answered 202) already in them.
    options: dict
    # Names those settings; the Start sends it back.
    base: str
    # That edit's start stage and `resend`; null when none waits.
    pending_start_stage: Stage | None = None
    resend: bool | None = None


class EditLockAcquireIn(BaseModel):
    """A token of the page's own making, so it can release a lock whose
    answer it never read. Without one the server makes it."""

    token: UUID | None = None


class EditLockTokenIn(BaseModel):
    token: UUID


class EditLockReleaseIn(BaseModel):
    token: UUID
    changed: bool = False


class EditLockRenewedOut(BaseModel):
    expires_at: datetime


class NewestRunOut(BaseModel):
    """The id and status of a recording's newest run (vts-6ybt). `parked`: a
    failed rerun whose recording shows its previous version again."""

    id: UUID
    status: str
    parked: bool = False


class RecordingOut(BaseModel):
    """A recording in the library (vts-8w1r).

    Deliberately not a TaskOut: a recording outlives the task that produced it,
    so it carries no status, no progress and no steps. `source_task_id` is null
    once that task is gone — the recording is what lasts.

    `duration_sec` and `language` are stored rather than derived, so they are
    still here after the media has been archived away.

    The list fills every field. A single read (by id, by task, a rename)
    fills `newest_run` too, but leaves `speaker_names` empty: the names are
    read for a page at a time.
    """

    id: UUID
    source_task_id: UUID | None = None
    title: str | None = None
    # True when the name was given to THIS recording rather than inherited from
    # its task — so a client can show that renaming it will stop following the
    # task, and that clearing the field restores the inherited name.
    title_is_custom: bool = False
    source_url: str | None = None
    duration_sec: float | None = None
    language: str | None = None
    tags: list[TagOut] = []
    has_transcript: bool = False
    # Where the recording is in its life: still being processed, finished, or
    # ended without finishing (vts-lzad).
    state: Literal["processing", "complete", "incomplete"] = "processing"
    # The processed transcript — its own artifact, and its own tab. Absent from
    # the payload before, so the tab was dead even where the file existed.
    has_redacted: bool = False
    # A finished summary is there, whichever ref of the vendor prompt made it.
    has_summary: bool = False
    # Which prompt result that summary is ({source, id}): the entry of
    # `prompt_results` with this ref is the summary, not a result beside it.
    summary_ref: dict | None = None
    # Whether the recording HAS media, which is not the same as media having
    # been deleted: most recordings never had any on their own.
    has_media: bool = False
    # What the media file the server serves is ("audio" or "video"), so a
    # client picks the element by the file rather than guessing from the
    # source URL (a YouTube or podcast URL has no extension); null without
    # media (vts-1fta).
    media_kind: Literal["video", "audio"] | None = None
    # A recording's own prompt results, snapshotted from the task that produced
    # it — so a "Memo" tab appears in the library and survives that task.
    prompt_results: list[dict] = []
    # The order of the run whose results are current; null when it has none.
    options: dict | None = None
    recorded_at: datetime | None = None
    created_at: datetime
    # When the recording entered the library; the library order and the keyset
    # cursor use it (vts-lzad).
    listed_at: datetime | None = None
    # When the owner first opened it; null means New (vts-6ybt).
    seen_at: datetime | None = None
    # When the recording was archived: its media freed, its text kept
    # (vts-6ybt). Null for a recording that was never archived.
    archived_at: datetime | None = None
    # Whether a new run of this recording can start: it needs the media, and
    # an archived recording has none (vts-6ybt).
    can_reprocess: bool = False
    # Named people on the recording, in order of first appearance; filled by
    # the list endpoint only (one query per page), empty on a single read
    # (vts-6ybt).
    speaker_names: list[str] = []
    # The recording's newest run, which may not be the one its content came
    # from: a rerun in Processing, or a failed rerun parked with the previous
    # version restored. Null without runs. Filled by the list (one query per
    # page) and by a single read (vts-6ybt).
    newest_run: NewestRunOut | None = None
    updated_at: datetime


class TranscriptEntryOut(BaseModel):
    """One timed line of a transcript — what makes a quote checkable."""

    start_sec: float
    end_sec: float
    text: str
    speaker: str | None = None


class RecordingTranscriptOut(BaseModel):
    """A recording's transcript, optionally windowed around a moment.

    `entries` is filled when `around_sec` was given; otherwise `content` holds
    the plain text.
    """

    recording_id: UUID
    title: str | None = None
    variant: str
    content: str = ""
    entries: list[TranscriptEntryOut] = []
    around_sec: float | None = None


class SearchHitOut(BaseModel):
    """One passage returned by corpus search (vts-uurt).

    `recording_id` is the stable identifier a client holds on to and can use to
    fetch the whole transcript later — deliberately not the task id, which goes
    away when the task is deleted while the recording remains.
    """

    chunk_id: UUID
    recording_id: UUID
    # The task the recording came from; null once the task is deleted. The
    # passage still opens on the recording page, which takes `recording_id`.
    source_task_id: UUID | None = None
    title: str | None = None
    text: str
    start_sec: float
    end_sec: float
    speakers: list[str] = []
    score: float


class SearchResultOut(BaseModel):
    """Search results, with the threshold that produced them.

    `threshold` is echoed back because an empty `hits` means "nothing in the
    corpus is this relevant" rather than "the corpus is empty" — and the caller
    cannot tell those apart without knowing where the bar was set.

    `total` counts everything above the threshold in the corpus, so a caller
    can tell a complete result from a first page without guessing.
    """

    hits: list[SearchHitOut]
    threshold: float
    query: str
    total: int = 0
    returned: int = 0
    offset: int = 0
    truncated: bool = False


class RecordingListOut(BaseModel):
    items: list[RecordingOut]
    total: int


class BatchResultOut(BaseModel):
    results: dict[str, str]


class MeOut(BaseModel):
    requested_by: str
    acting_as: str
    is_admin: bool


class AdminUsersOut(BaseModel):
    users: list[str]


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=10)
    p256dh: str = Field(min_length=1)
    auth: str = Field(min_length=1)
    user_agent: str | None = None

    @field_validator("endpoint")
    @classmethod
    def _public_address(cls, value: str) -> str:
        if not is_public_https_url(value):
            raise ValueError("must be the https address of a public push service")
        return value


class PushEndpointIn(BaseModel):
    endpoint: str = Field(min_length=10)


class PushConfigOut(BaseModel):
    enabled: bool
    public_key: str | None = None


class PushStatusOut(BaseModel):
    subscribed: bool
    endpoint: str | None = None


class ApiTokenCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class ApiTokenOut(BaseModel):
    id: UUID
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None = None


class ApiTokenCreateOut(ApiTokenOut):
    # The raw token, returned only at creation time. Never persisted by the
    # server in clear; never re-fetchable through GET.
    token: str


class TextSliceOut(BaseModel):
    """Paginated slice of a text artifact (transcript, summary, log).

    Returned in JSON mode (Accept: application/json) for endpoints whose
    plain-text form can exceed external clients' response budget
    (notably ChatGPT Custom Actions: ~30KB cap). Default plain-text mode
    is unaffected.

    `text` is the slice itself; the other fields let the caller iterate
    without an extra HEAD-style request.
    """
    text: str
    offset: int = Field(ge=0)
    length: int = Field(ge=0)
    total_length: int = Field(ge=0)
    is_end: bool


# ---------------------------------------------------------------------------
# Chunked upload schemas (vts-b8j)
# ---------------------------------------------------------------------------

class UploadConfigOut(BaseModel):
    chunked_threshold_bytes: int
    chunk_bytes: int
    max_upload_bytes: int


class UploadFileSpec(BaseModel):
    filename: str
    total_size: int
    # File.lastModified from the browser, epoch ms. Used only as the second
    # ordering signal, after the container's own creation_time (vts-vm0).
    last_modified: int | None = None


class UploadInitRequest(BaseModel):
    # Required for the legacy single-file flow; a multi-file request (`files`
    # non-empty) leaves these at their defaults and is not lying about a
    # filename/size it doesn't have — the handler never reads them in that
    # branch. The model validator below still requires them when `files` is
    # absent, so the single-file contract hasn't changed (vts-vm0).
    filename: str = ""
    total_size: int = 0
    language: str | None = None
    audio_only: bool = False
    transcript: bool = True
    diarize: bool = False
    speaker_no_manual_stop: bool = False
    prompts: str | None = None
    # JSON list of {deliver_to: "<target uuid>", variant?}, matching `prompts`
    # above: this flow carries its options as a sidecar rather than a request
    # model, so the list arrives encoded (vts-j2kh).
    delivery: str | None = None
    display_name: str | None = None
    # Tag names, applied to the recording when finalize creates the task
    # (vts-qwcj).
    tags: list[str] = Field(default_factory=list)
    # When present, this is a multi-file set and `filename`/`total_size` above
    # are ignored. Absent means the existing single-file flow (vts-vm0).
    files: list[UploadFileSpec] | None = None
    # The order to join `files` in, as indices into it, sent only when the
    # person arranged them by hand. Absent: the server decides
    # (vts.services.upload_order).
    order: list[StrictInt] | None = None

    @model_validator(mode="after")
    def _require_legacy_fields_or_files(self) -> "UploadInitRequest":
        if self.files:
            return self
        if not self.filename or self.total_size <= 0:
            raise ValueError("filename and total_size are required when files is absent")
        return self


class UploadInitOut(BaseModel):
    upload_id: str
    chunk_size: int
    files: list[dict] | None = None


class UploadOffsetOut(BaseModel):
    received: int
    total_size: int


# ---------------------------------------------------------------------------
# Speaker registry (vts-80i)
# ---------------------------------------------------------------------------


class SpeakerOut(BaseModel):
    id: str
    name: str
    sample_count: int


class SpeakerCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class SpeakerUpdateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class MoveVoiceSampleRequest(BaseModel):
    target_speaker_id: UUID


class MoveCandidateOut(BaseModel):
    id: str
    name: str
    sample_count: int
    # None when the candidate has no fragment from the same embedding model,
    # so the UI can show "—" instead of a fabricated distance.
    distance: float | None = None


class MergeSpeakersRequest(BaseModel):
    target_id: UUID


class VoiceSampleOut(BaseModel):
    id: str
    duration_sec: float
    source_task_id: str | None = None
    # The recording the fragment was cut from; all None once it is deleted
    # (the sample stays). The client names it with its title, else source_url.
    source_recording_id: str | None = None
    source_recording_title: str | None = None
    source_recording_url: str | None = None
    source_recorded_at: datetime | None = None
    created_at: datetime


class VoiceResolution(BaseModel):
    speaker_label: str
    action: str  # "bind_existing" | "bind_new" | "leave_anonymous" | "accept_auto"
    speaker_id: str | None = None
    new_name: str | None = None
    add_fragment: bool = True
    distance: float | None = None
    voice_sample_id: str | None = None  # winning fragment for the decision
    # What the user made of the match. The pipeline's own outcomes
    # (`speaker_registry.AUTOMATIC_OUTCOMES`) are not taken: a start at Speaker
    # matching drops bindings that have them.
    outcome: Literal[
        "confirmed", "rejected", "manual_match", "auto_accepted", "auto_overridden",
        "left_anonymous",
    ]
    is_noise: bool = False


class VoiceResolutionRequest(BaseModel):
    resolutions: list[VoiceResolution]
    continue_task: bool
