"""Runtime settings (spec 0002, plus the 0004 moderation LLM binding).

One source of truth per knob, each with its range declared so an unusable value
fails at startup rather than silently disabling a feature.

Each component binds its *own* model (ADR-0004): intent and moderation are
separate ``DSS_<COMPONENT>_MODEL`` knobs so a deployment can point them at
different models. The model name always comes from the environment
(``env_prefix="DSS_"``): ``DSS_INTENT_MODEL``, ``DSS_MODERATION_MODEL``, etc.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from dss.config.environment import AzureOpenAI, Observability, SchemaPacks
from dss.core.location.service import DEFAULT_NEAREST_MAX_KM

# Ships beside this module, so it resolves the same however the app is started.
DEFAULT_AREA_CSV = Path(__file__).resolve().parent / "areas.csv"

# Where the packs go. Anchored to this file, not the working directory: the
# service is started with `uvicorn --factory` from wherever the operator
# happens to be, and a relative default would resolve against that.
#
# `parents[3]` is the repo root from `src/dss/config/`. That holds for a source
# checkout, which is what the default is for. An installed wheel puts this
# module under `site-packages`, where there is no repo root and no
# `var/` — a deployment sets DSS_SCHEMA_PACK_DIR to a mounted path instead.
DEFAULT_PACK_DIR = Path(__file__).parents[3] / "var" / "schema-packs"


class Settings(BaseSettings):
    # extra="ignore": a real deployment's .env also carries non-DSS vars the LLM
    # SDK reads directly (OPENAI_API_KEY) and the Langfuse OTEL_* keys. Without
    # this, the dotenv source treats them as unknown fields and Settings() raises.
    model_config = SettingsConfigDict(
        env_prefix="DSS_", env_file=".env", extra="ignore"
    )

    # --- intent LLM binding (spec 0002) ---
    intent_model: str = "openai:gpt-4o-mini"
    intent_temperature: float = Field(0.0, ge=0.0, le=2.0)  # a classification
    intent_timeout_seconds: float = Field(5.0, gt=0.0)
    intent_retries: int = Field(1, ge=0)

    # --- moderation LLM binding (spec 0004: separate from composition) ---
    moderation_model: str = "openai:gpt-4o-mini"
    moderation_temperature: float = Field(0.0, ge=0.0, le=2.0)  # a judgment
    moderation_timeout_seconds: float = Field(5.0, gt=0.0)
    moderation_retries: int = Field(1, ge=0)

    # --- planner LLM binding (ADR-0004: each component binds its own) ---
    # A longer timeout than the single-shot components: the planner is a loop,
    # so one run is several model round-trips plus the provider calls between
    # them.
    #
    # More retries than the default 1, because the design leans on
    # `ModelRetry` in three places — an invented field, an unknown
    # resource_id, a capability with no loaded schema — and each one costs an
    # attempt.
    planner_model: str = "openai:gpt-4o-mini"
    planner_temperature: float = Field(0.0, ge=0.0, le=2.0)  # governed codes
    planner_timeout_seconds: float = Field(30.0, gt=0.0)
    planner_retries: int = Field(3, ge=0)

    # --- composer LLM binding ---
    # Warmer than the planner by default: this one writes the farmer's answer,
    # where a little variation reads better than a fixed phrasing.
    composer_model: str = "openai:gpt-4o-mini"
    composer_temperature: float = Field(0.3, ge=0.0, le=2.0)
    composer_timeout_seconds: float = Field(30.0, gt=0.0)
    composer_retries: int = Field(1, ge=0)

    # --- telemetry ---------------------------------------------------------
    # One name for the whole model configuration above, carried as a label on
    # every turn-level metric. Nothing derives it: two deployments can run the
    # same four models with different prompts or settings, and comparing them
    # is the point. A deployment that never sets it reports as "default",
    # which is honest — it has not named itself.
    model_profile: str = "default"

    # --- provider invocation (/select) ---
    # One slow provider must not block the turn. The timeout bounds a single
    # call; attempts bound how many times a *transient* failure is retried (a
    # defect is never retried — the same malformed request fails the same
    # way). Backoff doubles per attempt, because 429 is transient too and
    # retrying at once is what caused it.
    select_timeout_seconds: float = Field(5.0, gt=0.0)
    select_attempts: int = Field(3, ge=1)  # 0 would never call the provider
    select_backoff_seconds: float = Field(0.5, ge=0.0)

    # --- provider network wiring (gated) ----------------------------------
    # Discovery and invocation are the only components that leave for the OAN
    # network, and standing them up needs endpoints a local run does not have.
    # Both are optional so the app boots without them — unset, discovery finds
    # nobody, the planner and composer never run, and a turn still gets intent
    # + moderation (both real LLM calls). Set both (`network_enabled`) to light
    # up the real end-to-end path.
    discovery_base_url: str | None = None
    invocation_base_url: str | None = None  # the provider /select endpoint
    # Defaulted, unlike the two URLs: the packs are fetched to a known place
    # (`scripts/fetch_schema_packs.py`), so every checkout has one. Anchored to
    # the module rather than the working directory — `uvicorn --factory` is
    # started from wherever the operator is. A container has no repo root, so a
    # deployment sets DSS_SCHEMA_PACK_DIR to its mounted path.
    schema_pack_dir: Path | None = DEFAULT_PACK_DIR
    # How far around the turn's location to look for a provider. Only consulted
    # once the network is wired and the turn carries a geometry.
    discovery_radius_m: int = Field(25_000, ge=0)
    # Districts and blocks, and their centroids, for turning a place name the
    # farmer said ("Pune") into the point the discover call's spatial filter
    # needs. Checked in and generated by `scripts/generate_area_csv.py`, so
    # unlike the schema packs it is never fetched — a missing file is a broken
    # build, and the app refuses to boot rather than silently lose every
    # spatial filter. Anchored to the module, not the working directory,
    # because `uvicorn --factory` starts from wherever the operator is.
    area_csv_path: Path = DEFAULT_AREA_CSV
    # How far a device point may be from the known place that names it. Past
    # this the user is asked instead. A country with few known places needs a
    # wider guard.
    nearest_max_km: float = Field(DEFAULT_NEAREST_MAX_KM, gt=0.0)
    # A geocoder for names the file above does not carry. Unset, Photon is off
    # and the file is the only source.
    photon_base_url: str | None = None
    # A place lookup is a hint, not the answer: a slow geocoder must not hold
    # up the turn. 2 seconds by default; one ask can make several lookups, so
    # raising this adds up quickly.
    photon_timeout_seconds: float = Field(2.0, gt=0.0)
    # Countries Photon may answer from, e.g. "KE,UG". Empty means the countries
    # the area file covers. `NoDecode`: an operator types a comma list, and
    # pydantic-settings would otherwise insist on JSON.
    photon_country_codes: Annotated[tuple[str, ...], NoDecode] = ()
    # Off by default: some geocoders' terms forbid storing their answers. On,
    # a repeat question for a place is answered without a call.
    photon_cache_enabled: bool = False
    photon_cache_ttl_seconds: float = Field(86_400.0, gt=0.0)
    photon_cache_max_entries: int = Field(10_000, gt=0)

    @field_validator("photon_country_codes", mode="before")
    @classmethod
    def _split_country_codes(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(
                code.strip().upper() for code in value.split(",") if code.strip()
            )
        return value

    # --- the model gateway (ADR-0013) -------------------------------------
    # Every model call goes through the gateway, and each component's
    # `*_model` is a NAME the gateway resolves - `dss-composer`, not a vendor's
    # model id. Which vendor and which model that means is the gateway's
    # business, and changing it there needs no change here.
    #
    # Unset, the component strings fall back to what Pydantic AI makes of them
    # (`azure:<deployment>`, `openai:gpt-4o-mini`), which is the pre-gateway
    # path and goes when the gateway lands everywhere.
    gateway_url: str | None = None
    # The DSS's own credential for the gateway. Vendor keys are held by the
    # gateway and never reach this process.
    gateway_api_key: str = ""

    # The DSS's own id as sender on every network call.
    network_sender_id: str = "consumer.oan.dev"
    # The network host: receiver and network of every discover.
    network_host_id: str = "oan"
    # On: network calls name the turn's caller (`context.senderId`) as sender,
    # or `network_sender_id` when the caller sent none. Off: always the DSS.
    network_sender_from_turn_enabled: bool = False

    @field_validator("network_sender_id", "network_host_id", mode="before")
    @classmethod
    def _default_when_blank(cls, value: object, info: ValidationInfo) -> object:
        """An empty variable is an operator leaving it off, not an id.

        A blank id would go on the wire and fail at the network, far from its
        cause. `DSS_NETWORK_HOST_ID=` in an env template means "not set".
        """

        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name].default
        return value

    @property
    def network_enabled(self) -> bool:
        """Whether the real discovery + invocation path is configured.

        Both URLs or neither: with only one, a turn would fail deep in the
        planner rather than at startup. Better to treat a partial config as
        unwired and answer intent + moderation than to boot a runner that
        cannot plan.

        `schema_pack_dir` was a third condition until it gained a default, at
        which point it could never be unset and the check became a proxy for
        something it no longer measured. The guard moved to where it fires on
        the real condition: with the network on and no packs *loaded*, the
        composition root refuses to boot."""

        return (
            self.discovery_base_url is not None and self.invocation_base_url is not None
        )

    # Where the adopter policy pack is mounted. Unset → use the bundled defaults;
    # set-but-missing → raise (see policy_loader), never boot on a different config.
    policy_config_path: Path | None = None

    # The prompt registry: which template each LLM component's system prompt
    # comes from, per language (see configs/prompts.yaml). Relative to the
    # working directory like `evidence_dir` — the repo root locally, /app in
    # the image. A deployment that mounts its own prompts sets
    # DSS_PROMPT_CONFIG_PATH; missing → raise (see prompt_service), never boot
    # on a different config.
    prompt_config_path: Path = Path("configs/prompts.yaml")

    # The planner's Agent Skills, one folder per language holding one
    # `<category>/SKILL.md` per intent category (ADR-0025). Relative to the
    # working directory like `prompt_config_path`. A deployment that mounts its
    # own sets DSS_CAPABILITY_TOOLS_DIR; missing → raise, never boot without
    # the rules it was given.
    capability_tools_dir: Path = Path("capability_tools")

    # The clock the planner reads today's date from, as an IANA name. The
    # network's providers date their data in India time, and a UTC date is a
    # day behind it from 00:00 to 05:30 IST. An unknown name stops the boot.
    local_timezone: str = "Asia/Kolkata"

    # The registry that holds each sender's provider ranking, per capability
    # (ADR-0019, ADR-0020). The DSS holds no rankings of its own: set, it asks
    # the registry on every turn — one search fetching the sender's row and
    # the `default` row together. Unset → no ranking applies anywhere, every ask keeps
    # whichever providers discovery found, and the boot warns once.
    provider_preferences_base_url: str | None = None
    # A ranking lookup is routing, not the answer: a slow registry must not
    # hold up the turn. A call that misses this window counts as "no rows",
    # and the turn runs as if no preference existed.
    provider_preferences_timeout_seconds: float = Field(3.0, gt=0.0)

    # Where form turns keep their session state (ADR-0022). Unset → no store:
    # a form turn's session lasts that turn only and takes no lock.
    redis_url: str | None = None

    @field_validator("provider_preferences_base_url", "redis_url", mode="before")
    @classmethod
    def _unset_when_blank(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # Where the tenant's scheme catalog CSV is (issue #34). The intent model is
    # shown it (ADR-0021). `configs/schemes.csv` ships as a starting catalog;
    # compose and run-local.sh point here at it. Unset → no catalog, no ask
    # names a scheme, and the loader warns once at boot.
    # Set-but-missing raises, as the policy pack does.
    schemes_config_path: Path | None = None

    # Redaction of identity details before anything sees the turn (ADR-0015).
    # Off unless switched on; on, the rules path must name a file that loads,
    # or the app refuses to boot. `config/examples/redaction-rules.yaml` is a
    # ready file for India.
    redaction_enabled: bool = False
    redaction_config_path: Path | None = None

    # Languages translated at the DSS's edges (#174). Unset → off; set but
    # missing or malformed, the boot stops (see edge_translation_loader).
    edge_translation_config_path: Path | None = None

    # Compose passes an unset variable as "", which would be the working directory.
    @field_validator("edge_translation_config_path", mode="before")
    @classmethod
    def _treat_empty_as_off(cls, value: object) -> object:
        return None if value == "" else value

    # --- HTTP entrypoint (ADR-0006) ---------------------------------------
    # The concrete build that served the turn, echoed as `context.version`.
    dss_release: str = "v1.0.0"
    # A cap, not a rate limit — per-user limits belong to the caller. Zero
    # refuses every turn, which is how the saturated path is tested.
    # max_concurrent_turns: int = Field(32, ge=0) # future plan based on need
    # Checked after decompression: a small gzip payload can expand well past it.
    max_body_bytes: int = Field(1_000_000, ge=1)
    # Stands in for a real readiness probe until there is a dependency to probe.
    ready: bool = True
    # Wire StubLLM instead of a real provider, so the endpoint can be exercised
    # with no API key and no network (docs/PLAYBOOK.md). Never true in a
    # deployment — the answers are canned.
    stub_llm: bool = False

    # --- evidence ---------------------------------------------------------
    # The external evidence API does not exist yet, so records are written here
    # as JSON Lines in the meantime.
    evidence_dir: Path = Path("var/evidence")
    # Declared so the destination is configuration rather than a code change.
    # NOT wired — `entrypoint.composition.build_runner` warns if it is set.
    evidence_url: str | None = None

    @property
    def telemetry_path(self) -> Path:
        return self.evidence_dir / "telemetry.jsonl"

    @property
    def turns_path(self) -> Path:
        return self.evidence_dir / "turns.jsonl"


# The settings below read the process environment only, never `.env`: the
# OpenTelemetry SDK, logfire and the scripts read it that way, so the DSS sees
# what they see.
_PROCESS_ENVIRONMENT = SettingsConfigDict(extra="ignore")


class ObservabilitySettings(BaseSettings):
    model_config = _PROCESS_ENVIRONMENT

    otlp_endpoint: str = Field(
        "", validation_alias=Observability.OTEL_EXPORTER_OTLP_ENDPOINT
    )
    traces_exporter: str = Field(
        "", validation_alias=Observability.OTEL_TRACES_EXPORTER
    )
    # Only an exact `true` opts in: the cost is a farmer's words leaving the process.
    include_message_content: str = Field(
        "", validation_alias=Observability.DSS_TRACE_INCLUDE_MESSAGE_CONTENT
    )
    log_level: str = Field("INFO", validation_alias=Observability.DSS_LOG_LEVEL)

    @property
    def is_tracing_enabled(self) -> bool:
        return bool(self.otlp_endpoint)

    @property
    def should_include_message_content(self) -> bool:
        return self.include_message_content == "true"


class SchemaPackSettings(BaseSettings):
    model_config = _PROCESS_ENVIRONMENT

    github_token: str = Field("", validation_alias=SchemaPacks.GITHUB_TOKEN)


class AzureOpenAISettings(BaseSettings):
    model_config = _PROCESS_ENVIRONMENT

    endpoint: str = Field("", validation_alias=AzureOpenAI.AZURE_OPENAI_ENDPOINT)
    api_key: str = Field("", validation_alias=AzureOpenAI.AZURE_OPENAI_API_KEY)
