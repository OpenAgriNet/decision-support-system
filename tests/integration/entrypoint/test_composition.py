"""Tier 3 — the composition root wires the live orchestrator.

No network and no model keys: the LLM ports are stubbed and the discovery /
invocation adapters are exercised only for *construction*, never a call. These
tests pin the seam the design leans on — supplying the three network settings
swaps the unwired discovery for the real client — and that the wired branch
assembles the planner's schema dicts correctly from real schema packs.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

import httpx
import pytest

from dss.adapters.provider_preferences.registry import RegistryProviderPreferences
from dss.config.settings import Settings
from dss.core.forms.models import FormContext
from dss.core.forms.registry import FormLookup, FormRegistry
from dss.core.intent.models import InteractionType, SubjectCategory
from dss.core.schema_packs.models import SchemaPackFiles
from dss.core.settlement.models import AskSettlement, Frame, Settled
from dss.core.shared.models import TextQuery
from dss.entrypoint.composition.root import (
    _aclose_for,
    _discovers_nothing,
    _Network,
    _network,
    _NoRankings,
    _settle_asks,
    build_runner,
)
from dss.entrypoint.composition.schema_packs import (
    load_schema_packs,
    planner_schemas,
)
from dss.orchestration.orchestrator import Orchestrator
from dss.ports.turn import TurnRunner
from tests.support.asks import an_ask
from tests.support.discovery import a_discovery

SCHEMA_PACKS_FIXTURE_ROOT = (
    Path(__file__).parents[1]
    / "adapters"
    / "schema_packs"
    / "fixtures"
    / "network-specs"
    / "schema"
)


def _settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(stub_llm=True, evidence_dir=tmp_path, **overrides)


def _no_preferences():
    """No registry configured — what `_network` is handed on an unconfigured
    deployment, which is every one of these tests."""

    return _NoRankings()


def _wire(settings: Settings, **fetch) -> _Network:
    """The network as `build_runner` builds it: the packs first."""

    return _network(
        settings,
        packs=load_schema_packs(settings, **fetch),
        preferences=_no_preferences(),
    )


def test_an_unknown_timezone_refuses_to_boot(tmp_path: Path) -> None:
    """Caught at boot, not when the first planner turn reads the date."""

    with pytest.raises(ZoneInfoNotFoundError):
        build_runner(_settings(tmp_path, local_timezone="Asia/Atlantis"))


def test_an_absent_capability_tools_folder_refuses_to_boot(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="capability tools dir"):
        build_runner(_settings(tmp_path, capability_tools_dir=tmp_path / "missing"))


def test_build_runner_returns_a_turn_runner(tmp_path: Path) -> None:
    runner = build_runner(_settings(tmp_path))

    assert isinstance(runner, Orchestrator)
    assert isinstance(runner, TurnRunner)  # satisfies the driving port


def test_unwired_network_discovers_nothing(tmp_path: Path) -> None:
    network = _wire(_settings(tmp_path))

    # the seam is the single unwired function, and the planner's dicts are empty
    assert network.discover is _discovers_nothing
    assert network.schemas == {} and network.schema_context_index == {}
    # nothing was opened, so there is nothing to close
    assert network.client is None


def test_wired_network_builds_theplanner_schemas(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=SCHEMA_PACKS_FIXTURE_ROOT,
    )
    assert settings.network_enabled

    network = _wire(settings)

    # the real client replaced the unwired stand-in...
    assert network.discover is not _discovers_nothing
    # opened for the process; the lifespan closes it
    assert network.client is not None
    # ...the schema packs loaded: the context index is keyed by the advertised
    # @type, which differs from the "MandiPrice" pack folder name.
    assert "openagrinet:MandiPrice" in network.schema_context_index
    # ...and the planner's filter schemas are keyed the same way. The fixture is
    # a Direct-answer pack with no `filterable_paths`, so it is (correctly) left
    # out of `schemas` while still resolvable through the context index.
    assert set(network.schemas) <= set(network.schema_context_index)


def test_with_no_packs_every_ask_settles(tmp_path: Path) -> None:
    """Unwired there are no packs, so nothing says an ask needs anything."""

    settle = _settle_asks(load_schema_packs(_settings(tmp_path)), FormRegistry())
    rain = an_ask(
        subject_categories=SubjectCategory.WEATHER,
        interaction_type=InteractionType.OBSERVE,
    )

    assert settle(
        (rain,), discovery=a_discovery(), accepts_forms=True, values_by_ask={}
    ) == (AskSettlement(rain, Settled(Frame(slots=()))),)


def test_the_network_refuses_to_boot_with_no_packs(tmp_path: Path) -> None:
    """Network on, zero packs: refuse, rather than answer every turn no_match.

    This is the guard that used to live in `network_enabled`'s three-way
    check. It fires on the real condition — nothing loaded — instead of on a
    setting being None, so a mounted directory that failed to mount is loud
    rather than silently indistinguishable from "no provider serves this".

    The message has to name the fetch, because the fix is to run it.
    """

    empty = tmp_path / "no-packs"
    empty.mkdir()
    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=empty,
    )

    def fetches_nothing(**_kwargs) -> tuple[str, ...]:
        return ()

    with pytest.raises(ValueError, match="fetch_schema_packs"):
        load_schema_packs(settings, fetch=fetches_nothing)


def test_the_network_refuses_to_boot_with_no_pack_folder(tmp_path: Path) -> None:
    """No folder means forms are off. Discovery cannot run without one."""

    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=None,
    )

    with pytest.raises(ValueError, match="DSS_SCHEMA_PACK_DIR"):
        load_schema_packs(settings)


async def test_the_runner_builds_inside_a_running_event_loop(tmp_path: Path) -> None:
    """`uvicorn --factory` calls `create_app` from inside its own loop.

    `config.load()` runs in `Server.serve()`, so the factory is invoked with a
    loop already running. Reading the packs with `anyio.run` therefore raised
    `RuntimeError: Already running asyncio in this thread` — the first real
    turn against a wired network could never start.

    An `async` test is the whole point: every other test here calls
    `build_runner` synchronously, where `anyio.run` is free to start a loop,
    so all of them passed while the documented start command was broken.
    """

    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=SCHEMA_PACKS_FIXTURE_ROOT,
    )

    runner = build_runner(settings)

    assert isinstance(runner, Orchestrator)


def test_packs_already_on_disk_are_not_re_fetched(tmp_path: Path) -> None:
    """Present packs mean no network call at all.

    Otherwise every restart would depend on GitHub being reachable, and
    `--reload` would fetch on every save — enough to exhaust the API's 60
    calls an hour. The fake raises rather than returning, so a call cannot
    pass unnoticed.
    """

    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=SCHEMA_PACKS_FIXTURE_ROOT,
    )

    def must_not_be_called(**_kwargs) -> tuple[str, ...]:
        raise AssertionError("fetched with packs already on disk")

    network = _wire(settings, fetch=must_not_be_called)

    assert network.discover is not _discovers_nothing
    assert "openagrinet:MandiPrice" in network.schema_context_index


def test_build_runner_passes_the_fetch_through(tmp_path: Path) -> None:
    """`build_runner` is what `create_app` calls, so the seam has to reach it.

    Testing `load_schema_packs` alone would leave the wiring untested: a fake on one
    side and a call that never forwards the argument on the other both pass,
    and the refusal would never fire in the process that matters.
    """

    empty = tmp_path / "no-packs"
    empty.mkdir()
    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=empty,
    )

    calls: list[dict] = []

    def records(**kwargs) -> tuple[str, ...]:
        calls.append(kwargs)
        return ()

    with pytest.raises(ValueError, match="fetch_schema_packs"):
        build_runner(settings, fetch=records)

    assert calls == [{"dest": empty}]


def _pack_missing_x_jsonld() -> SchemaPackFiles:
    # No `x-jsonld` key — the shape that broke `provider_discovery.index`
    # against a real network-specs checkout (commit e1c4b82).
    return SchemaPackFiles(
        pack_name="Sample",
        version="v0.1",
        profile_json='{"filterable_paths": []}',
        attributes_yaml="""
components:
  schemas:
    Sample:
      type: object
""",
        examples_json=(),
    )


def test_a_pack_missing_its_x_jsonld_block_does_not_crash_the_boot() -> None:
    # `build_capability_index` already skips a pack like this rather than
    # raising (see provider_discovery/index.py's `PACK_DEFECTS`). The
    # planner's schema dict must degrade the same way, not take down
    # `build_runner` for every other capability over one bad pack.
    schemas = planner_schemas((_pack_missing_x_jsonld(),))

    assert schemas == {}


def _pack_with_non_dict_profile() -> SchemaPackFiles:
    # `profile.json` parses to a list, not an object — valid JSON, wrong
    # shape. `parse_domain_schema` indexes it with a string key and raises
    # `TypeError`, which is one of `PACK_DEFECTS` but was not one of the
    # exceptions this loop used to catch.
    return SchemaPackFiles(
        pack_name="Sample",
        version="v0.1",
        profile_json="[]",
        attributes_yaml="""
components:
  schemas:
    Sample:
      x-jsonld:
        "@type": openagrinet:Sample
""",
        examples_json=(),
    )


def test_a_pack_with_a_non_dict_profile_does_not_crash_the_boot() -> None:
    schemas = planner_schemas((_pack_with_non_dict_profile(),))

    assert schemas == {}


def test_an_api_pack_is_not_a_planner_schema() -> None:
    """Its calls are forms, not filters a `select` is checked against."""
    grievance = SchemaPackFiles(
        pack_name="Grievance",
        version="v0.1",
        profile_json=json.dumps(
            {
                "semantic_model": "provider-api",
                "filterable_paths": ["beckn:resourceAttributes.scheme.code"],
            }
        ),
        attributes_yaml=_GRIEVANCE_ATTRIBUTES.read_text(encoding="utf-8"),
        examples_json=(),
    )

    assert planner_schemas((grievance,)) == {}


def _write_good_pack(root: Path) -> None:
    pack_dir = root / "MandiPrice" / "v0.1"
    pack_dir.mkdir(parents=True)
    (pack_dir / "attributes.yaml").write_text(
        """
components:
  schemas:
    MandiPrice:
      x-jsonld:
        "@context": "https://schemas.openagrinet.global/schema/MandiPrice/v0.1/context.jsonld"
        "@type": openagrinet:MandiPrice
""",
        encoding="utf-8",
    )
    (pack_dir / "profile.json").write_text("{}", encoding="utf-8")
    (pack_dir / "examples").mkdir()


def _write_malformed_pack(root: Path) -> None:
    # Two version directories under one pack — `FilesystemSchemaPackSource`
    # itself refuses to pick one, and skips the pack (see its `_PACK_DEFECTS`).
    pack_dir = root / "Broken"
    (pack_dir / "v0.1").mkdir(parents=True)
    (pack_dir / "v0.1" / "attributes.yaml").write_text(
        "components: {}", encoding="utf-8"
    )
    (pack_dir / "v0.2").mkdir(parents=True)
    (pack_dir / "v0.2" / "attributes.yaml").write_text(
        "components: {}", encoding="utf-8"
    )


def test_a_skipped_pack_is_logged_for_an_operator_to_see(
    tmp_path: Path, caplog
) -> None:
    schema_root = tmp_path / "schema"
    _write_good_pack(schema_root)
    _write_malformed_pack(schema_root)
    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=schema_root,
    )

    with caplog.at_level("WARNING"):
        load_schema_packs(settings)

    # `SchemaPackSkipped.pack_name` and `.reason` both reach the log — an
    # operator reading it can tell which pack and why, not just "something
    # was skipped" (see `SchemaPackSkipped`'s docstring: "has to reach an
    # operator rather than pass silently").
    assert any("Broken" in record.message for record in caplog.records)


async def test_aclose_for_closes_the_shared_client() -> None:
    client = httpx.AsyncClient()
    assert not client.is_closed

    await _aclose_for(client)()

    # the lifespan closes the process's one client on shutdown, releasing its
    # connection pool rather than leaking it
    assert client.is_closed


async def test_aclose_for_none_is_a_safe_noop() -> None:
    # the unwired path opens no client, so the lifespan's close must still be
    # callable without a client to close
    await _aclose_for(None)()


# --- redaction -------------------------------------------------------------

_REGEX_ONLY = """\
entities:
  phone: keep
identifiers:
  - type: regex
    rules:
      - entity: phone
        kind: pattern
        pattern: '[6-9]\\d{9}'
"""


async def test_redaction_off_passes_the_turn_through(tmp_path: Path) -> None:
    from dss.entrypoint.composition.root import _redaction
    from dss.orchestration.redaction import pass_through

    assert _redaction(_settings(tmp_path)) is pass_through


async def test_redaction_on_redacts_with_the_rules_file(tmp_path: Path) -> None:
    from dss.entrypoint.composition.root import _redaction

    rules = tmp_path / "redaction-rules.yaml"
    rules.write_text(_REGEX_ONLY)
    redact = _redaction(
        _settings(tmp_path, redaction_enabled=True, redaction_config_path=rules)
    )

    result = await redact(["call 9876543210"])

    assert result.texts == ("call «phone_1»",)
    assert result.visibility.values == {"«phone_1»": "9876543210"}


def test_an_identifier_that_cannot_be_built_stops_the_boot(tmp_path: Path) -> None:
    from dss.entrypoint.composition.root import _redaction
    from dss.ports.pii_identifier import IdentifierUnavailableError

    rules = tmp_path / "redaction-rules.yaml"
    rules.write_text("entities:\n  phone: keep\nidentifiers:\n  - type: nope\n")

    with pytest.raises(IdentifierUnavailableError, match="nope"):
        _redaction(
            _settings(tmp_path, redaction_enabled=True, redaction_config_path=rules)
        )


# --- edge translation --------------------------------------------------------

_TRANSLATION = Path(__file__).parent / "fixtures" / "edge-translation.yaml"


def _prompts():
    from dss.config.prompt_service import build_prompt_service

    return build_prompt_service(Path(__file__).parents[3] / "configs" / "prompts.yaml")


def test_no_translation_path_builds_no_routes(tmp_path: Path) -> None:
    from dss.entrypoint.composition.root import _build_translation_routes

    assert _build_translation_routes(_settings(tmp_path), prompts=_prompts()) == {}


@pytest.fixture
def azure_placeholders(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped translator is an `azure:` deployment. Building its client
    reads these, and calls nothing."""

    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://azure.invalid/openai/v1")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "placeholder")


@pytest.mark.usefixtures("azure_placeholders")
def test_an_llm_entry_builds_an_llm_route(tmp_path: Path) -> None:
    from dss.adapters.translator.llm import LLMTranslator
    from dss.core.shared.language import ENGLISH
    from dss.entrypoint.composition.root import _build_translation_routes

    routes = _build_translation_routes(
        Settings(evidence_dir=tmp_path, edge_translation_config_path=_TRANSLATION),
        prompts=_prompts(),
    )

    assert list(routes) == ["gu"]
    assert isinstance(routes["gu"].translator, LLMTranslator)
    assert routes["gu"].to == ENGLISH


def test_an_llm_route_with_a_model_uses_its_own(tmp_path: Path) -> None:
    from dss.entrypoint.composition.root import _build_translation_routes

    config = tmp_path / "edge-translation.yaml"
    config.write_text(
        "languages:\n  gu: {to: en, adapter: llm, model: openai:a-translator}\n"
    )
    routes = _build_translation_routes(
        Settings(evidence_dir=tmp_path, edge_translation_config_path=config),
        prompts=_prompts(),
    )

    translator = routes["gu"].translator
    assert translator._batch_llm._model == "openai:a-translator"
    assert translator._stream_llm._model == "openai:a-translator"


@pytest.mark.usefixtures("azure_placeholders")
def test_an_llm_route_times_each_direction_as_its_own_stage(tmp_path: Path) -> None:
    from dss.entrypoint.composition.root import _build_translation_routes
    from dss.observability.stages import Stage

    routes = _build_translation_routes(
        Settings(evidence_dir=tmp_path, edge_translation_config_path=_TRANSLATION),
        prompts=_prompts(),
    )

    translator = routes["gu"].translator
    assert translator._batch_llm._stage is Stage.TRANSLATION_IN
    assert translator._stream_llm._stage is Stage.TRANSLATION_OUT


def test_stubbed_models_put_every_route_on_the_stub(tmp_path: Path) -> None:
    """`DSS_STUB_LLM` means no model is called, translation included."""

    from dss.adapters.translator.stub import StubTranslator
    from dss.entrypoint.composition.root import _build_translation_routes

    routes = _build_translation_routes(
        _settings(tmp_path, edge_translation_config_path=_TRANSLATION),
        prompts=_prompts(),
    )

    assert isinstance(routes["gu"].translator, StubTranslator)


async def test_a_gujarati_turn_goes_in_and_out_through_the_stub(
    tmp_path: Path,
) -> None:
    from dss.core.shared.language import ENGLISH, LanguageTag
    from dss.core.shared.models import (
        ClaimDelta,
        Geometry,
        Location,
        TextQuery,
        TurnContext,
        TurnFinished,
        UserTurn,
    )

    gujarati = LanguageTag("gu")
    runner = build_runner(
        _settings(tmp_path, edge_translation_config_path=_TRANSLATION)
    )
    turn = UserTurn(
        input=TextQuery(text="આજે વરસાદ પડશે?"),
        session_id="s1",
        transaction_id="t1",
        source_lang=gujarati,
        target_lang=gujarati,
        channel="web",
        location=Location(geometry=Geometry(coordinates=[73.7898, 19.9975])),
    )

    events = [
        event
        async for event in runner.run(
            turn,
            TurnContext(
                trace_id="t1", message_id="m1", session_id="s1", sender_id="c1"
            ),
        )
    ]

    assert isinstance(runner, Orchestrator)
    text_path = runner._paths[TextQuery]
    stub = text_path._edge_translation.routes["gu"].translator
    first = stub.calls[0]
    assert (first.from_lang, first.to_lang) == (gujarati, ENGLISH)
    finished = events[-1]
    assert isinstance(finished, TurnFinished)
    assert finished.outcome.status.value == "no_match"
    assert finished.content
    assert all(block.text.startswith("[gu] ") for block in finished.content)
    assert any(isinstance(event, ClaimDelta) for event in events)


# --------------------------------------------------------------- preferences


def test_no_registry_url_warns_that_no_ranking_applies(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Unset is a real deployment state — every ask keeps what discovery
    found — but an operator has to be told, or a ranking that silently never
    applies looks exactly like a registry that returned nothing."""

    with caplog.at_level("WARNING"):
        build_runner(_settings(tmp_path))

    assert any(
        "no sender provider ranking applies" in record.message
        for record in caplog.records
    )


def test_a_registry_url_without_the_network_boots_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Harmless — an unwired run calls no provider for a ranking to order —
    but a half-configured deployment must read as one in the log."""

    with caplog.at_level("WARNING"):
        build_runner(
            _settings(tmp_path, provider_preferences_base_url="http://registry.local")
        )

    assert any(
        "DSS_PROVIDER_PREFERENCES_BASE_URL" in record.message
        for record in caplog.records
    )


def test_a_registry_url_swaps_the_registry_adapter_in(tmp_path: Path) -> None:
    """Registry mode rides the network's own HTTP client, so the swap happens
    where that client exists (ADR-0020). The YAML book handed in is the
    fallback and must be replaced, not wrapped."""

    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=SCHEMA_PACKS_FIXTURE_ROOT,
        provider_preferences_base_url="https://registry.example",
    )

    network = _wire(settings)

    assert isinstance(network.preferences, RegistryProviderPreferences)


_GRIEVANCE_ATTRIBUTES = (
    Path(__file__).parents[2] / "fixtures" / "api_packs" / "grievance_attributes.yaml"
)
_PMFBY_SUPPORT = FormContext(scheme="PMFBY", category="Grievance", action="support")
_API_PROFILE = '{"semantic_model": "provider-api"}'


def _write_grievance_pack(root: Path) -> Path:
    version_dir = root / "Grievance" / "v0.1"
    version_dir.mkdir(parents=True)
    (version_dir / "attributes.yaml").write_text(
        _GRIEVANCE_ATTRIBUTES.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (version_dir / "profile.json").write_text(_API_PROFILE, encoding="utf-8")
    return root


def _forms_of(runner: TurnRunner) -> FormLookup:
    assert isinstance(runner, Orchestrator)
    return runner._paths[TextQuery]._forms


def test_the_text_path_gets_the_forms_built_from_the_api_packs(
    tmp_path: Path,
) -> None:
    pack_root = _write_grievance_pack(tmp_path / "schema")

    runner = build_runner(_settings(tmp_path, schema_pack_dir=pack_root))

    assert isinstance(runner, Orchestrator)
    assert _forms_of(runner).find(_PMFBY_SUPPORT) is not None


def test_no_packs_boots_with_no_forms_and_says_how_to_fetch(
    tmp_path: Path, caplog
) -> None:
    with caplog.at_level("WARNING"):
        runner = build_runner(_settings(tmp_path, schema_pack_dir=tmp_path / "absent"))

    assert isinstance(runner, Orchestrator)
    assert _forms_of(runner).find(_PMFBY_SUPPORT) is None
    assert any("fetch_schema_packs.py" in record.message for record in caplog.records)


def test_packs_with_no_api_pack_boot_with_no_forms_and_say_so(
    tmp_path: Path, caplog
) -> None:
    """A folder from an older fetch holds catalog packs only."""
    version_dir = tmp_path / "schema" / "MandiPrice" / "v0.1"
    version_dir.mkdir(parents=True)
    (version_dir / "attributes.yaml").write_text("components: {}", encoding="utf-8")
    (version_dir / "profile.json").write_text(
        '{"semantic_model": "generalised"}', encoding="utf-8"
    )

    with caplog.at_level("WARNING"):
        runner = build_runner(_settings(tmp_path, schema_pack_dir=tmp_path / "schema"))

    assert _forms_of(runner).find(_PMFBY_SUPPORT) is None
    assert any("no forms" in record.message for record in caplog.records)


def test_a_form_left_out_is_logged_for_an_operator_to_see(
    tmp_path: Path, caplog
) -> None:
    pack_root = _write_grievance_pack(tmp_path / "schema")
    copy = pack_root / "GrievanceCopy" / "v0.1"
    copy.mkdir(parents=True)
    for name in ("attributes.yaml", "profile.json"):
        (copy / name).write_text(
            (pack_root / "Grievance" / "v0.1" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    with caplog.at_level("WARNING"):
        build_runner(_settings(tmp_path, schema_pack_dir=pack_root))

    assert any("PMFBY/Grievance/support" in r.message for r in caplog.records)


def test_a_malformed_api_pack_does_not_stop_the_boot(tmp_path: Path, caplog) -> None:
    """A root schema that is a list once raised AttributeError while the
    pack's fields were flattened, before any skip rule could run."""
    pack_root = _write_grievance_pack(tmp_path / "schema")
    broken = pack_root / "Broken" / "v0.1"
    broken.mkdir(parents=True)
    (broken / "attributes.yaml").write_text(
        "components: {schemas: {Broken: [1, 2]}}", encoding="utf-8"
    )
    (broken / "profile.json").write_text(_API_PROFILE, encoding="utf-8")

    with caplog.at_level("WARNING"):
        runner = build_runner(_settings(tmp_path, schema_pack_dir=pack_root))

    assert isinstance(runner, Orchestrator)
    assert _forms_of(runner).find(_PMFBY_SUPPORT) is not None
    assert any("Broken" in record.message for record in caplog.records)


def test_no_pack_dir_turns_forms_off(tmp_path: Path, caplog) -> None:
    with caplog.at_level("INFO"):
        runner = build_runner(_settings(tmp_path, schema_pack_dir=None))

    assert isinstance(runner, Orchestrator)
    assert _forms_of(runner).find(_PMFBY_SUPPORT) is None
    assert any("forms are off" in record.message for record in caplog.records)


def test_a_pack_the_source_cannot_read_is_logged(tmp_path: Path, caplog) -> None:
    pack_root = _write_grievance_pack(tmp_path / "schema")
    for version in ("v0.1", "v0.2"):
        (pack_root / "Twice" / version).mkdir(parents=True)
        (pack_root / "Twice" / version / "attributes.yaml").write_text(
            "components: {}", encoding="utf-8"
        )

    with caplog.at_level("WARNING"):
        build_runner(_settings(tmp_path, schema_pack_dir=pack_root))

    assert any(
        "Twice" in record.message and "unreadable" in record.message
        for record in caplog.records
    )


def test_a_wired_network_indexes_grievance_but_plans_no_filters_for_it(
    tmp_path: Path,
) -> None:
    """The context index holds only packs the capability index kept too."""
    pack_root = tmp_path / "schema"
    shutil.copytree(SCHEMA_PACKS_FIXTURE_ROOT, pack_root)
    grievance_dir = _write_grievance_pack(pack_root) / "Grievance" / "v0.1"
    # Like the real pack's examples: no subjectCategories.
    (grievance_dir / "examples").mkdir()
    (grievance_dir / "examples" / "pmfby-support.json").write_text(
        '{"scheme": {"code": "PMFBY"}}', encoding="utf-8"
    )
    (grievance_dir / "profile.json").write_text(
        json.dumps(
            {
                "semantic_model": "provider-api",
                "interaction_type": "Transact",
                "filterable_paths": ["beckn:resourceAttributes.scheme.code"],
            }
        ),
        encoding="utf-8",
    )
    settings = _settings(
        tmp_path,
        discovery_base_url="https://discovery.example/oan",
        invocation_base_url="https://select.example/oan",
        schema_pack_dir=pack_root,
    )

    network = _wire(settings)

    assert "openagrinet:Grievance" in network.schema_context_index
    assert "openagrinet:MandiPrice" in network.schema_context_index
    assert "openagrinet:Grievance" not in network.schemas
