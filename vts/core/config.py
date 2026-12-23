from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from pydantic_settings.sources.providers.env import EnvSettingsSource


class _YamlSource(PydanticBaseSettingsSource):
    """config.yaml as a settings source ranked below the environment.

    Reading the file is deferred to call time and goes through the module-level
    `_load_yaml_overrides`, looked up by name rather than captured: the test
    suite stubs that name out (conftest's autouse isolation) so no test ever
    reads the host's real config, and a captured reference would defeat it.
    """

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        # Not used: __call__ returns the whole mapping at once.
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(_load_yaml_overrides())


# Fields that accept comma-separated strings from the environment.
_CSV_LIST_FIELDS = frozenset({
    "oauth_allowed_emails",
    "oauth_allowed_domains",
})


class _CsvEnvSource(EnvSettingsSource):
    """Env source that accepts CSV strings for designated list fields.

    pydantic-settings normally requires list fields to be JSON-encoded in env
    vars (e.g. ``'["a", "b"]'``).  This subclass transparently converts plain
    comma-separated values (e.g. ``"a@b.com,c@d.com"``) to a list before the
    standard JSON-decode path runs, so both formats work.

    Also handles the legacy VTS_MCP_OAUTH_BASE_URL env var by splitting it into
    public_base_url (stripping the mcp_path suffix) when VTS_PUBLIC_BASE_URL is
    not set.
    """

    def __call__(self) -> dict[str, Any]:
        import os
        result = super().__call__()
        # Promote legacy VTS_MCP_OAUTH_BASE_URL → public_base_url when needed.
        if "public_base_url" not in result:
            legacy_base = os.environ.get("VTS_MCP_OAUTH_BASE_URL", "")
            if legacy_base:
                raw = legacy_base.rstrip("/")
                mcp_path = (result.get("mcp_path") or os.environ.get("VTS_MCP_PATH") or "/mcp").rstrip("/")
                if mcp_path and raw.endswith(mcp_path):
                    raw = raw[: -len(mcp_path)]
                result["public_base_url"] = raw
        return result

    def prepare_field_value(
        self,
        field_name: str,
        field: Any,
        value: Any,
        value_is_complex: bool,
    ) -> Any:
        if field_name in _CSV_LIST_FIELDS and isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if not (stripped.startswith("[") and ('"' in stripped or "'" in stripped)):
                # CSV — convert to a proper list so super() gets a list, not a
                # raw string it would try to JSON-decode and fail on.
                # The quote guard prevents bracket-local-part email addresses
                # (e.g. "[email@example.com]") from being mis-classified as JSON.
                return [item.strip() for item in stripped.split(",") if item.strip()]
            # Looks like a JSON array (contains quotes) — let the standard path handle it.
        return super().prepare_field_value(field_name, field, value, value_is_complex)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VTS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "dev"
    host: str = "0.0.0.0"
    port: int = 8080

    database_url: str = Field(
        default="postgresql+asyncpg://vts:vts@postgres:5432/vts",
        description="Async SQLAlchemy DSN.",
    )
    redis_url: str = "redis://redis:6379/0"
    redis_prefix: str = "vts:"

    prompts_dir: Path = Path("/opt/vts/prompts")
    artifacts_root: Path = Path("/srv/vts-data")

    admin_emails: list[str] = []

    whisper_url: str = "http://whisper:9000"
    whisper_backend: str = "asr"
    diarization_url: str = "http://diarization:9100"
    diarization_backend: str = "pyannote"
    # Diarization stays opt-in: it costs a full extra pass over the audio and
    # gives nothing for single-voice recordings.
    diarization_enabled_default: bool = False
    # An utterance splits only when a speaker group clears BOTH thresholds.
    # Short backchannels ("угу") are where diarization is least reliable, so
    # splitting on them trades readable text for a low-confidence signal.
    diarization_min_words: int = 2
    diarization_min_seconds: float = 0.8
    # Speakers below this share of total speech are phantoms from music or echo.
    diarization_min_speaker_share: float = 0.05
    # Cosine distance below which a low-share speaker is auto-flagged as noise
    # (echo / a real speaker's own voice cut on a pause), if it is also close to
    # some LARGER-share speaker. Separate from speaker_match_max_distance_auto:
    # that answers "same voice in the registry", this answers "echo of another
    # speaker in THIS recording". Never folds a speaker with no embedding, and
    # never folds a large-share speaker no matter how close (vts-552 / vts-0ws).
    diarization_noise_max_distance: float = 0.25
    # Cosine distance thresholds for matching a voice fragment to a known
    # speaker (see nearest_speakers / bucket). Vectors are unnormalised, so
    # cosine (not L2) is the only sane operator. Calibrated 2026-07-17 against
    # the reference meeting: 0.25 caught every true match and rejected every
    # false one on that dataset — see docs/ARCHITECTURE.md "Speaker matching".
    speaker_match_max_distance_auto: float = 0.25      # <= -> auto-bind (conservative start)
    speaker_match_max_distance_candidate: float = 0.55  # > -> not even a candidate
    # Safety bound on nearest_speakers, NOT a UX top-N: the resolution dialog
    # must show ALL of the user's candidates sorted by distance so a real
    # match is never hidden behind a cutoff (a hidden match forces the user
    # into creating a duplicate person, see vts-552). 100 is far above any
    # expected personal registry size, so "all candidates" behavior holds in
    # practice — this only guards against a pathological registry with
    # hundreds/thousands of speakers.
    speaker_match_candidates_cap: int = 100
    speaker_preview_count: int = 3
    speaker_preview_seconds: float = 5.0
    speaker_preview_min_segment: float = 2.0
    llm_url: str = "http://llama:8000/v1"
    llm_api_key: str | None = None
    llm_model: str = "Qwen2.5-7B-Instruct-Q4"
    llm_tokenizer_path: Path | None = None
    llm_temperature: float = 0.2
    llm_top_p: float | None = None
    llm_min_p: float | None = None
    llm_repeat_penalty: float | None = None
    llm_thinking: bool | None = None
    llm_chat_timeout_seconds: int = 600
    # Corpus indexing (vts-twe7). Served by the same gateway as the chat model,
    # so no new sidecar: only the model name differs. Empty disables indexing
    # entirely rather than failing every completed task.
    embedding_model: str = "bge-m3"
    embedding_dimensions: int = 1024
    # Measured on the deployment: 32 texts in 1.49s (~21 chunks/s), so a whole
    # recording indexes in seconds. The ceiling is for a stalled gateway, not
    # for normal work.
    embedding_timeout_seconds: int = 120
    embedding_batch_size: int = 32
    embedding_enabled: bool = True
    # Corpus search (vts-uurt). Below this cosine similarity a result is not
    # returned at all — the requirement is an empty answer rather than the
    # nearest irrelevant passages. Calibrated on the real corpus: answerable
    # queries scored 0.521-0.762, unanswerable ones 0.317-0.379.
    #
    # Raising it has a cost that is easy to miss: retrieval is cross-language
    # (bge-m3 is multilingual, and English queries find the same Russian
    # passages), but English scores measure 0.00-0.04 below their Russian
    # equivalents — the weakest measured cross-language hit was 0.493. Much
    # above 0.45 and non-Russian queries start coming back empty while Russian
    # ones still work.
    search_threshold: float = 0.45
    llm_final_timeout_seconds: int = 1800
    # Streaming timeouts (vts-gouq). The segment stage generates for 10-17
    # minutes at 9-13 tokens/s, so a total-duration timeout cannot separate
    # "slow but working" from "wedged" — silence between chunks can.
    llm_stream_idle_timeout_seconds: int = 120
    # Separate and much larger: it covers model load, measured at 75 s cold,
    # with time-to-first-token of 14-16 s once warm. That figure holds only for
    # small prompts — it is a BASE, and prefill is added on top (vts-0nx3).
    llm_stream_first_chunk_timeout_seconds: int = 300
    # Prefill speed, measured on prod from ollama's own slot print_timing on a
    # 104k-token prompt: 43.7-44.3 tok/s, steady across the whole run. The
    # first-token wait is base + input_tokens / this * slack, capped. Without
    # it a 51.8k-token final summary died on the 300 s base every time while
    # the backend was working perfectly.
    llm_prefill_tokens_per_second: float = 44.0
    llm_first_chunk_cap_seconds: int = 2400
    # Overall ceiling = clamp(max_tokens / min_tps * slack, floor, cap).
    llm_min_tokens_per_second: float = 3.0
    llm_ceiling_slack_multiplier: float = 1.5
    llm_ceiling_floor_seconds: int = 300
    llm_ceiling_cap_seconds: int = 3600
    ytdlp_cookies_file: Path | None = None
    ytdlp_cookies_from_browser: list[str] = Field(default_factory=list)
    ytdlp_youtube_player_client: str | None = None
    ytdlp_youtube_po_token: str | None = None
    ytdlp_verbose: bool = False

    segment_target_seconds: int = 300
    segment_search_window_seconds: int = 30
    segment_overlap_seconds: int = 3
    trim_silence_threshold_db: float = -35.0
    trim_silence_min_duration_sec: float = 0.4
    trim_silence_max_seconds: float = 30.0
    language_detection_confidence_threshold: float = 0.60

    transcribe_parallel_per_task: int = 2
    worker_max_active_tasks: int = 4
    tasks_page_size: int = 10
    lane_network_slots: int = 1
    lane_ffmpeg_slots: int = 2
    lane_gpu_slots: int = 1
    # 0 = derive from core count. Diarization is CPU-bound and fastest at 8
    # threads (16 measured slower), so a 16-core box fits two at once; a third
    # would just make all three slower. Sized from the host because this is a
    # public project and the deploy machine is not ours to assume.
    lane_diarize_slots: int = 0
    gpu_asr_burst: int = 3
    event_throttle_hz: int = 4
    services_database_write_throttle_ms: int = 150
    task_cancel_ttl_seconds: int = 3600

    night_mode_enabled: bool = False
    night_mode_start_hour: int = 22
    night_mode_end_hour: int = 7

    progress_weights_enabled: bool = True
    progress_weights_recompute_interval_seconds: int = 604800
    progress_weights_min_samples: int = 5

    timezone: str | None = None
    mcp_enabled: bool = True
    mcp_path: str = "/mcp"

    # Canonical OAuth / session settings (Task 1: vts-u8n).
    # AliasChoices lists both the new VTS_OAUTH_* env vars and the deprecated
    # VTS_MCP_OAUTH_* aliases so existing deployments keep working unchanged.
    public_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "VTS_PUBLIC_BASE_URL",
            "public_base_url",
        ),
    )
    oauth_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "VTS_OAUTH_ENABLED",
            "VTS_MCP_OAUTH_ENABLED",
            "oauth_enabled",
        ),
    )
    oauth_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "VTS_OAUTH_CLIENT_ID",
            "VTS_MCP_OAUTH_CLIENT_ID",
            "oauth_client_id",
        ),
    )
    oauth_client_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "VTS_OAUTH_CLIENT_SECRET",
            "VTS_MCP_OAUTH_CLIENT_SECRET",
            "oauth_client_secret",
        ),
    )
    oauth_allowed_emails: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "VTS_OAUTH_ALLOWED_EMAILS",
            "VTS_MCP_OAUTH_ALLOWED_EMAILS",
            "oauth_allowed_emails",
        ),
    )
    oauth_allowed_domains: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "VTS_OAUTH_ALLOWED_DOMAINS",
            "VTS_MCP_OAUTH_ALLOWED_DOMAINS",
            "oauth_allowed_domains",
        ),
    )
    # Pluggable login provider (vts-sf93.1). One provider per installation;
    # "google" keeps the VTS_OAUTH_CLIENT_* settings above.
    auth_provider: Literal["google", "entra", "oidc"] = Field(
        default="google",
        validation_alias=AliasChoices("VTS_AUTH_PROVIDER", "auth_provider"),
    )
    entra_tenant_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_ENTRA_TENANT_ID", "entra_tenant_id"),
    )
    entra_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_ENTRA_CLIENT_ID", "entra_client_id"),
    )
    entra_client_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_ENTRA_CLIENT_SECRET", "entra_client_secret"),
    )
    entra_api_scope: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_ENTRA_API_SCOPE", "entra_api_scope"),
    )
    oidc_discovery_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_OIDC_DISCOVERY_URL", "oidc_discovery_url"),
    )
    oidc_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_OIDC_CLIENT_ID", "oidc_client_id"),
    )
    oidc_client_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_OIDC_CLIENT_SECRET", "oidc_client_secret"),
    )
    oidc_email_claim: str = Field(
        default="email",
        validation_alias=AliasChoices("VTS_OIDC_EMAIL_CLAIM", "oidc_email_claim"),
    )
    oidc_scopes: str = Field(
        default="openid email profile",
        validation_alias=AliasChoices("VTS_OIDC_SCOPES", "oidc_scopes"),
    )
    # Accept an email the IdP has not marked email_verified (only when the IdP
    # never lets users edit their own address).
    oidc_trust_unverified_email: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "VTS_OIDC_TRUST_UNVERIFIED_EMAIL", "oidc_trust_unverified_email"
        ),
    )
    session_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "VTS_SESSION_SECRET",
            "session_secret",
        ),
    )
    session_secret_file: Path = Field(
        default=Path("/opt/vts/state/session_secret"),
        validation_alias=AliasChoices(
            "VTS_SESSION_SECRET_FILE",
            "session_secret_file",
        ),
    )
    session_max_age_days: int = Field(
        default=30,
        validation_alias=AliasChoices(
            "VTS_SESSION_MAX_AGE_DAYS",
            "session_max_age_days",
        ),
    )

    # Operator identity for the rendered /privacy page. All optional; if
    # left unset, /privacy renders without a specific operator name and
    # tells the reader to ask whoever shared the instance.
    operator_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_OPERATOR_NAME", "operator_name"),
    )
    operator_contact: str | None = Field(
        default=None,
        validation_alias=AliasChoices("VTS_OPERATOR_CONTACT", "operator_contact"),
    )
    operator_instance_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "VTS_OPERATOR_INSTANCE_NAME",
            "operator_instance_name",
        ),
    )

    # Token budgeting for the summarization pipeline
    # Context-window fallback when no LLM backend can be detected/answers
    # (see vts/services/llm_backends.py). YAML: summary.n_ctx.
    summary_n_ctx: int = 32768
    summary_safety_margin: int = 768

    # Transcript segmentation for the segment (rewrite) stage. YAML:
    # summary.segmentation. auto: send the whole transcript when it clearly
    # fits the context window, else split (with overflow fallback to split);
    # never: always whole (explicit task error when it cannot fit);
    # always: always split (legacy behavior).
    summary_segmentation: Literal["always", "never", "auto"] = "auto"
    # Upper bound for the context-derived segment window when splitting.
    # YAML: summary.segment.window_cap.
    summary_segment_window_cap: int = 8192
    # Lower bound for that window. Measured 2026-08-19: the segment stage is a
    # filler-cleanup pass, and past ~1500 tokens of input the model stops
    # editing and echoes the text back verbatim, so the window must be able to
    # go below the legacy 2000 floor. YAML: summary.segment.window_floor.
    summary_segment_window_floor: int = 2000

    # Verbatim-smooth rewrite targets (see TokenBudgetConfig): input minus
    # fillers/repetitions, not a synopsis.
    summary_segment_ratio: float = 0.78
    summary_segment_min_ratio: float = 0.65
    summary_segment_max_ratio: float = 0.90
    summary_segment_min_floor: int = 200
    summary_segment_max_cap: int = 1800

    summary_pack_ratio: float = 0.90
    summary_pack_min_ratio: float = 0.80
    summary_pack_max_ratio: float = 0.95
    summary_pack_min_floor: int = 400
    summary_pack_batch_max_input_tokens: int = 12000

    summary_final_ratio: float = 0.70
    summary_final_min_ratio: float = 0.60
    summary_final_max_ratio: float = 0.80

    # Web Push (VAPID) — if any of these are empty, push is disabled at runtime.
    vapid_public_key: str | None = None
    vapid_private_key: str | None = None
    vapid_subject: str = "mailto:admin@example.com"

    secrets_key: str = ""  # VTS_SECRETS_KEY: Fernet key for delivery-target secrets
    delivery_max_attempts: int = 5
    delivery_backoff_base_seconds: int = 60
    delivery_backoff_cap_seconds: int = 3600
    delivery_claim_batch: int = 10
    delivery_stuck_seconds: int = 600
    # Recheck interval for deliveries parked in waiting_adapter. A missing plugin
    # only reappears on a restart, so polling often would spin for nothing.
    delivery_adapter_wait_seconds: int = 300

    # Whether deliveries may go to private addresses. Respected by adapters that
    # ask (vts/delivery/addresses.py), not enforced on the others.
    delivery_allow_private_addresses: bool = True

    # Delivery plugin loader (vts-j8gz). Sources are objects, so they are set
    # in YAML or as JSON in the env — deliberately NOT via the CSV shorthand,
    # which only produces lists of strings.
    #
    # Each entry: {"repo": "owner/name", "token_env": "VTS_PLUGIN_TOKEN_X"}.
    # `token_env` is the NAME of an environment variable, never the token
    # itself, so the secret stays in the host env file and out of config.
    # Empty means a public repository, which needs no token at all.
    delivery_plugin_sources: list[dict[str, str]] = []
    delivery_plugin_cache_dir: Path = Path("/opt/vts/state/plugins")
    # Where the MCP OAuth proxy keeps client registrations and refresh tokens.
    # FastMCP defaults to a platformdirs path (/root/.local/share) that lives
    # in the container's ephemeral layer, so every image update wiped it and
    # every client had to authorise again. /opt/vts is a host mount, so state
    # kept here survives a redeploy. Contains live refresh tokens: created
    # 0700, like session_secret above.
    mcp_oauth_state_dir: Path = Field(
        default=Path("/opt/vts/state/mcp-oauth"),
        validation_alias=AliasChoices(
            "VTS_MCP_OAUTH_STATE_DIR",
            "mcp_oauth_state_dir",
        ),
    )
    # Belongs to load-time validation rather than the loader: when true, an
    # adapter refused for contract incompatibility is fatal instead of merely
    # logged. Default soft, so one bad plugin cannot stop the service.
    delivery_plugin_contract_strict: bool = False

    # Chunked upload settings
    upload_chunked_threshold_bytes: int = 52_428_800
    upload_chunk_bytes: int = 8_388_608
    max_upload_bytes: int = 2_147_483_648
    # Cap on how many files one upload set may contain (vts-vm0). The total
    # size limit is max_upload_bytes above, shared across the whole set.
    upload_max_files: int = 10
    upload_session_ttl_seconds: int = 86_400
    # Background sweep that deletes uploads abandoned before finalize (vts-ee3).
    upload_gc_enabled: bool = True
    upload_gc_interval_seconds: int = 3_600
    # Sweep for expired browser sessions (vts-akf8). Redis used to reclaim
    # these itself via the key TTL; a row does not expire on its own, so
    # without this the table keeps every session ever issued. It only reclaims
    # space — whether a session is live is decided by the expires_at filter in
    # session_store.lookup, never by how recently this ran.
    session_gc_enabled: bool = True
    session_gc_interval_seconds: int = 3_600
    # How long a reprocessing's previous results are kept (vts-wzoc), counted
    # from when the version was made. 0 keeps them forever. A version that an
    # unfinished run may still go back to stays however old it is. The working
    # audio in a version goes as soon as no run needs it, whatever this says.
    versions_retention_days: int = Field(default=60, ge=0)
    versions_gc_interval_seconds: int = Field(default=86_400, ge=1)

    # Feature flags
    features_donor_clone: bool = False

    # Metrics collection
    metrics_enabled: bool = True
    metrics_jsonl_path: Path = Path("/opt/vts/logs/metrics.jsonl")
    metrics_redundancy_shingle_n: int = 3
    metrics_redundancy_simhash_bits: int = 64
    metrics_redundancy_max_hamming: int = 3

    @field_validator("ytdlp_cookies_file", mode="before")
    @classmethod
    def _normalize_optional_cookie_path(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="before")
    @classmethod
    def _mcp_oauth_alias_promotion(cls, data: Any) -> Any:
        """Accept legacy VTS_MCP_OAUTH_* keys as aliases until 1.2.x.
        Canonical VTS_OAUTH_* (or oauth_* yaml) wins when both are set."""
        if not isinstance(data, dict):
            return data
        alias_map = {
            "mcp_oauth_enabled": "oauth_enabled",
            "mcp_oauth_client_id": "oauth_client_id",
            "mcp_oauth_client_secret": "oauth_client_secret",
            "mcp_oauth_allowed_emails": "oauth_allowed_emails",
            "mcp_oauth_allowed_domains": "oauth_allowed_domains",
        }
        for legacy, canonical in alias_map.items():
            if legacy in data and canonical not in data:
                data[canonical] = data[legacy]
        # Split legacy mcp_oauth_base_url into public_base_url (host part).
        if "mcp_oauth_base_url" in data and "public_base_url" not in data:
            raw = str(data["mcp_oauth_base_url"]).rstrip("/")
            # Strip the trailing mcp_path if present.
            mcp_path = data.get("mcp_path", "/mcp").rstrip("/")
            if mcp_path and raw.endswith(mcp_path):
                raw = raw[: -len(mcp_path)]
            data["public_base_url"] = raw
        return data

    @classmethod
    def settings_customise_sources(cls, settings_cls: type[BaseSettings], **kwargs: Any) -> tuple[Any, ...]:  # type: ignore[override]
        sources = super().settings_customise_sources(settings_cls, **kwargs)
        # Replace the default EnvSettingsSource with our CSV-aware subclass.
        sources = tuple(
            _CsvEnvSource(settings_cls) if isinstance(src, EnvSettingsSource) else src
            for src in sources
        )
        # config.yaml goes in as a source ranked BELOW the environment, not as
        # constructor arguments (vts-hx0y). Passed as arguments it outranked
        # every other source, so a key present in the file silently ignored its
        # VTS_* variable while a key absent from it honoured one — and on the
        # prod host the file is read from /opt/vts/config/config.yaml, so a
        # command run with an explicit VTS_DATABASE_URL could still address
        # production. Order is now the ordinary env > file > default.
        return (*sources, _YamlSource(settings_cls))

    def is_admin(self, email: str) -> bool:
        normalized = email.strip().lower()
        return normalized in {item.strip().lower() for item in self.admin_emails}


_DEFAULT_CONFIG_PATH = Path("/opt/vts/config/config.yaml")


def _load_yaml_overrides() -> dict[str, Any]:
    local_path = Path("config.yaml")
    path = _DEFAULT_CONFIG_PATH if _DEFAULT_CONFIG_PATH.exists() else local_path
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except PermissionError:
        # The deployed config is 600 root:root (vts-bz6), so an unprivileged
        # process on the prod host cannot read it — which is the healthy case,
        # not an error. Fall through to a local config.yaml if there is one
        # rather than dying on a raw Errno 13.
        if path != local_path and local_path.exists():
            text = local_path.read_text(encoding="utf-8")
        else:
            return {}
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        return {}
    return _normalize_yaml_overrides(data)


def _flatten_nested_overrides(
    source: dict[str, Any],
    *,
    prefix: str,
    destination: dict[str, Any],
) -> None:
    for key, value in source.items():
        full_key = f"{prefix}_{key}"
        if isinstance(value, dict):
            _flatten_nested_overrides(
                value,
                prefix=full_key,
                destination=destination,
            )
            continue
        destination.setdefault(full_key, value)


def _normalize_yaml_overrides(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize structured YAML blocks into flat Settings keys.

    Supports nested sections such as:
      services.database.url -> database_url
      ytdlp.youtube.player_client -> ytdlp_youtube_player_client
      metrics.redundancy.shingle_n -> metrics_redundancy_shingle_n
      summary.segment.ratio -> summary_segment_ratio
    """
    normalized: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            _flatten_nested_overrides(
                value,
                prefix=key,
                destination=normalized,
            )
    # In the new YAML schema root config is structured; legacy flat keys
    # (for example, database_url or summary_segment_ratio) are ignored.
    # Structured aliases for the consolidated directories section.
    if "dirs_artifacts" in normalized:
        normalized["artifacts_root"] = normalized["dirs_artifacts"]
    if "dirs_prompts" in normalized:
        normalized["prompts_dir"] = normalized["dirs_prompts"]
    # Structured aliases for the consolidated services section.
    services_aliases = {
        "services_database_url": "database_url",
        "services_redis_url": "redis_url",
        "services_redis_prefix": "redis_prefix",
        "services_whisper_url": "whisper_url",
        "services_whisper_backend": "whisper_backend",
        "services_diarization_url": "diarization_url",
        "services_diarization_backend": "diarization_backend",
        "services_diarization_enabled_default": "diarization_enabled_default",
        "services_diarization_min_words": "diarization_min_words",
        "services_diarization_min_seconds": "diarization_min_seconds",
        "services_diarization_min_speaker_share": "diarization_min_speaker_share",
        "services_diarization_noise_max_distance": "diarization_noise_max_distance",
        "services_speaker_match_max_distance_auto": "speaker_match_max_distance_auto",
        "services_speaker_match_max_distance_candidate": "speaker_match_max_distance_candidate",
        "services_speaker_match_candidates_cap": "speaker_match_candidates_cap",
        "services_speaker_preview_count": "speaker_preview_count",
        "services_speaker_preview_seconds": "speaker_preview_seconds",
        "services_speaker_preview_min_segment": "speaker_preview_min_segment",
        "services_llm_url": "llm_url",
        "services_llm_api_key": "llm_api_key",
        "services_llm_model": "llm_model",
        "services_embedding_model": "embedding_model",
        "services_search_threshold": "search_threshold",
        "services_embedding_enabled": "embedding_enabled",
        "services_embedding_batch_size": "embedding_batch_size",
        "services_embedding_timeout_seconds": "embedding_timeout_seconds",
        "services_llm_temperature": "llm_temperature",
        "services_llm_top_p": "llm_top_p",
        "services_llm_min_p": "llm_min_p",
        "services_llm_repeat_penalty": "llm_repeat_penalty",
        "services_llm_chat_timeout_seconds": "llm_chat_timeout_seconds",
        "services_llm_final_timeout_seconds": "llm_final_timeout_seconds",
        "services_llm_stream_idle_timeout_seconds": "llm_stream_idle_timeout_seconds",
        "services_llm_stream_first_chunk_timeout_seconds": "llm_stream_first_chunk_timeout_seconds",
        "services_llm_prefill_tokens_per_second": "llm_prefill_tokens_per_second",
        "services_llm_first_chunk_cap_seconds": "llm_first_chunk_cap_seconds",
        "services_llm_min_tokens_per_second": "llm_min_tokens_per_second",
        "services_llm_ceiling_slack_multiplier": "llm_ceiling_slack_multiplier",
        "services_llm_ceiling_floor_seconds": "llm_ceiling_floor_seconds",
        "services_llm_ceiling_cap_seconds": "llm_ceiling_cap_seconds",
        "services_llm_tokenizer_path": "llm_tokenizer_path",
        "services_llm_thinking": "llm_thinking",
        # Legacy aliases kept for backwards compatibility
        "services_llama_url": "llm_url",
        "services_llama_model": "llm_model",
        "services_llama_temperature": "llm_temperature",
        "services_llama_top_p": "llm_top_p",
        "services_llama_min_p": "llm_min_p",
        "services_llama_repeat_penalty": "llm_repeat_penalty",
        "services_llama_chat_timeout_seconds": "llm_chat_timeout_seconds",
        "services_llama_final_timeout_seconds": "llm_final_timeout_seconds",
        "services_llama_tokenizer_path": "llm_tokenizer_path",
    }
    for source_key, target_key in services_aliases.items():
        if source_key in normalized:
            normalized[target_key] = normalized[source_key]
    # Structured aliases for runtime environment settings.
    if "environment_productive" in normalized:
        productive = bool(normalized["environment_productive"])
        normalized["environment"] = "prod" if productive else "dev"
    if "environment_host" in normalized:
        normalized["host"] = normalized["environment_host"]
    if "environment_port" in normalized:
        normalized["port"] = normalized["environment_port"]
    if "environment_timezone" in normalized:
        normalized["timezone"] = normalized["environment_timezone"]
    return normalized


# The genuine loader, kept under a second name so tests that are ABOUT config
# .yaml can restore it: conftest stubs `_load_yaml_overrides` for every test so
# none of them reads the host's real config (on the prod host that is
# /opt/vts/config/config.yaml).
_real_load_yaml_overrides = _load_yaml_overrides


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    # config.yaml is NOT passed as constructor arguments here: those outrank
    # every settings source, which is what let the file silently beat the
    # environment (vts-hx0y). It is read by _YamlSource instead, ranked below
    # the env source in settings_customise_sources.
    return Settings()
