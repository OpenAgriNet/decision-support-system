"""Tier 1 — Settings binding and its tolerance of unrelated env vars."""

from __future__ import annotations

import pytest

from dss.config.settings import ObservabilitySettings, Settings


# `_env_file=None` on the tests that assert code defaults: `Settings` loads a
# `.env` (env_prefix `DSS_`), which is developer-local and git-ignored, so a
# `.env` setting e.g. `DSS_INTENT_MODEL` would make a "defaults" test assert
# that developer's config instead of the code default. Disabling the dotenv
# source pins these to the values declared in `settings.py`. Tests that use
# `monkeypatch.setenv` are testing the override path and read the environment on
# purpose.
def test_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.moderation_temperature == 0.0
    assert settings.intent_model == "openai:gpt-4o-mini"
    assert settings.moderation_model == "openai:gpt-4o-mini"


def test_the_pack_directory_default_ignores_the_working_directory(
    monkeypatch, tmp_path
) -> None:
    """`uvicorn --factory` is started from wherever the operator happens to be.

    A relative default would resolve against that, so the same command finds
    the packs from the repo root and not from anywhere else. Anchored to the
    module's own location instead.
    """

    monkeypatch.chdir(tmp_path)

    directory = Settings().schema_pack_dir

    assert directory is not None
    assert directory.is_absolute()
    assert directory.parts[-2:] == ("var", "schema-packs")


def test_the_two_base_urls_are_what_enable_the_network() -> None:
    """The gate is the two URLs, not three settings.

    It used to require `schema_pack_dir` too, so that a discovery URL with no
    packs to resolve capabilities against read as unwired rather than failing
    deep in the planner. That setting now has a working default and is never
    unset, so the check moved: with the network on and no packs *loaded*, the
    composition root refuses to boot. Which fires on the real condition
    instead of on a proxy for it.
    """

    assert not Settings().network_enabled  # neither URL set

    half = Settings(discovery_base_url="https://discovery.example/oan")
    assert not half.network_enabled

    both = Settings(
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
    )
    assert both.network_enabled


def test_the_planner_and_composer_bind_their_own_models() -> None:
    """ADR-0004: each component binds its own model. The planner and composer
    were the two that did not — they took whatever a caller passed and set no
    temperature, timeout or retries at all, while intent and moderation read
    all three from here."""

    settings = Settings(_env_file=None)

    assert settings.planner_model
    assert settings.planner_temperature == 0.0
    assert settings.planner_timeout_seconds == 30.0
    # the planner's design leans on ModelRetry in three places, so the
    # framework default of 1 is too few
    assert settings.planner_retries == 3

    assert settings.composer_model
    assert settings.composer_timeout_seconds == 30.0


def test_the_planner_model_is_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DSS_PLANNER_MODEL", "anthropic:claude-sonnet-5")
    monkeypatch.setenv("DSS_PLANNER_RETRIES", "5")

    settings = Settings()

    assert settings.planner_model == "anthropic:claude-sonnet-5"
    assert settings.planner_retries == 5


def test_provider_call_timeout_and_retries_have_defaults() -> None:
    """A slow provider must not block a turn indefinitely, and a transient
    failure gets more than one chance. Both configurable per deployment."""

    settings = Settings(_env_file=None)

    assert settings.select_timeout_seconds == 5.0
    assert settings.select_attempts == 3
    assert settings.select_backoff_seconds == 0.5


def test_provider_call_retries_are_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSS_SELECT_ATTEMPTS", "5")
    monkeypatch.setenv("DSS_SELECT_TIMEOUT_SECONDS", "2.5")

    settings = Settings()

    assert settings.select_attempts == 5
    assert settings.select_timeout_seconds == 2.5


def test_zero_attempts_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero attempts would never call the provider at all — a config that
    silently answers nothing."""

    monkeypatch.setenv("DSS_SELECT_ATTEMPTS", "0")

    with pytest.raises(ValueError):
        Settings()


def test_each_component_binds_its_own_model(monkeypatch: pytest.MonkeyPatch) -> None:
    # The model name comes from the environment, per component (ADR-0004).
    monkeypatch.setenv("DSS_INTENT_MODEL", "openai:gpt-4o")
    monkeypatch.setenv("DSS_MODERATION_MODEL", "anthropic:claude-sonnet-5")
    settings = Settings()
    assert settings.intent_model == "openai:gpt-4o"
    assert settings.moderation_model == "anthropic:claude-sonnet-5"


def test_unrelated_env_vars_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # An LLM/Langfuse key in the environment must not make Settings() raise.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:3000")
    Settings()  # must not raise


def test_out_of_range_temperature_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DSS_MODERATION_TEMPERATURE", "9")
    with pytest.raises(ValueError):
        Settings()


def test_the_nearest_place_guard_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSS_NEAREST_MAX_KM", "12.5")

    assert Settings(_env_file=None).nearest_max_km == 12.5


@pytest.mark.parametrize(
    "name",
    [
        "DSS_PHOTON_TIMEOUT_SECONDS",
        "DSS_PHOTON_CACHE_TTL_SECONDS",
        "DSS_PHOTON_CACHE_MAX_ENTRIES",
    ],
)
def test_a_photon_limit_of_zero_raises(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A zero timeout fails every call, and a zero size keeps nothing. Fail at
    startup, not on the first farmer."""

    monkeypatch.setenv(name, "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_an_empty_translation_path_turns_translation_off(monkeypatch) -> None:
    """Compose passes an unset variable as an empty string, and an empty path
    would be the working directory."""

    monkeypatch.setenv("DSS_EDGE_TRANSLATION_CONFIG_PATH", "")

    assert Settings(_env_file=None).edge_translation_config_path is None


def test_a_blank_provider_preferences_url_counts_as_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`docker-compose.yml` passes the variable empty when the operator sets
    nothing, and an empty string must mean "no registry", not a base URL."""

    monkeypatch.setenv("DSS_PROVIDER_PREFERENCES_BASE_URL", "")

    assert Settings().provider_preferences_base_url is None


def test_blank_network_ids_keep_their_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blank id would go on the wire and fail at the network, far from its
    cause. `DSS_NETWORK_HOST_ID=` in an env template means "not set"."""

    monkeypatch.setenv("DSS_NETWORK_HOST_ID", "")
    monkeypatch.setenv("DSS_NETWORK_SENDER_ID", "  ")

    settings = Settings(_env_file=None)

    assert settings.network_host_id == "oan"
    assert settings.network_sender_id == "consumer.oan.dev"


def test_exporter_settings_ignore_dot_env(monkeypatch, tmp_path) -> None:
    """logfire reads only the process environment. Were the DSS to read `.env`
    too, the two could disagree on where traces go."""

    (tmp_path / ".env").write_text("OTEL_TRACES_EXPORTER=none\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OTEL_TRACES_EXPORTER", raising=False)

    assert ObservabilitySettings().traces_exporter == ""
