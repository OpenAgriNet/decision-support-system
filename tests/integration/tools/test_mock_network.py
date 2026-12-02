"""Tier 2 — the mock network over a real socket.

Asserted through the DSS's own adapter, not by reading the mock's JSON: what
matters is that `HttpCapabilityDiscovery` maps the response into a capability,
because that is what a turn depends on. A test checking the mock's own output
would pass while the DSS silently dropped every resource — which is what
happens when `informationMode` is missing.

The mock reads the same `DSS_SCHEMA_PACK_DIR` the DSS reads, so it can only
advertise a `@type` the DSS can route. Here that directory is built in
`tmp_path` from the packs' real `x-jsonld`, so no `@context` URL is written by
hand.
"""

from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from dss.adapters.discovery.client import HttpCapabilityDiscovery
from dss.adapters.invocation.client import HttpCapabilityInvocation
from dss.adapters.schema_packs.filesystem import FilesystemSchemaPackSource
from dss.core.forms.models import ActionReply
from dss.core.intent.models import PlaceSource, ResolvedPlace
from dss.core.planner.resource_attributes import build_resource_attributes
from dss.core.provider_discovery.models import (
    ProviderCapability,
    ProviderQuery,
    ProviderQueryResult,
)
from dss.core.provider_discovery.schema_pack_cache import SchemaPackCache
from dss.core.shared.models import Geometry, ProviderFailureKind
from dss.ports.invocation import ProviderCallFailedError
from tests.support.pack_schema import FIXTURE_PACK_ROOT, validate_resource_attributes
from tests.support.providers import build_capability
from tools.mock_network.app import DEFAULT_QUESTIONS, MOCK_OTP, build_mock_app
from tools.mock_network.generators import (
    advisory_answer,
    mandi_answer,
    weather_answer,
)

_WEATHER = "openagrinet:WeatherObservation"
_MANDI = "openagrinet:MandiPrice"
_ADVISORY = "openagrinet:KnowledgeAdvisory"
_GRIEVANCE = "openagrinet:Grievance"


def _benchmark_questions() -> list[dict]:
    """The raw entries the mock reads, with their written answers."""

    with DEFAULT_QUESTIONS.open("rb") as file:
        return tomllib.load(file)["question"]


_PROFILE = '{"filterable_paths": ["beckn:resourceAttributes.observationType"]}'


def _attributes_yaml(pack: str) -> str:
    """A pack declaring just what the discovery adapter reads from one.

    `x-jsonld` (for the `@context` the request carries) plus
    `informationMode`, which is what makes a resource a capability rather than
    a Direct answer.
    """

    return f"""
components:
  schemas:
    {pack}:
      type: object
      x-beckn-container: resourceAttributes
      x-jsonld:
        "@context": "https://openagrinet.github.io/network-specs/schema/{pack}/v0.1/context.jsonld"
        "@type": openagrinet:{pack}
      allOf:
        - type: object
          required: [informationMode]
          properties:
            informationMode:
              type: string
              enum: [OnDemand, Direct]
"""


def _write_pack(root: Path, pack: str, category: str) -> None:
    version = root / pack / "v0.1"
    (version / "examples").mkdir(parents=True)
    (version / "attributes.yaml").write_text(_attributes_yaml(pack), encoding="utf-8")
    (version / "profile.json").write_text(_PROFILE, encoding="utf-8")
    (version / "examples" / "sample.json").write_text(
        json.dumps({"subjectCategories": [category]}), encoding="utf-8"
    )


# WeatherObservation's filterable paths. The pack also advertises
# `forecastHorizon` and `updateFrequency` — facts about the provider, not
# filters — and they are deliberately absent, so a select never sends them.
_WEATHER_FILTERABLE = (
    "informationMode",
    "subjectCategories",
    "supportedObservationTypes",
    "supportedParameters",
    "geographicGranularities",
    "observationType",
    "source.sourceId",
    "location",
    "parameters[].parameter",
)


def _planner_attributes(capability: ProviderCapability, model_filled: dict) -> dict:
    """`resourceAttributes` as the planner builds them, for a turn in Akola.

    Two steps make a select request, and only the first adds `@type`: the
    planner assembles the attributes, then the adapter wraps them in the
    envelope. Calling the adapter with a bare dict would send something no
    real turn sends, and the mock — which routes on `@type`, as the real
    network does — would rightly not recognise it.

    The turn carries its point, as the benchmark's weather questions do: the
    mock keys a weather answer on it.
    """

    return build_resource_attributes(
        capability=capability,
        subject_category="Weather",
        place=ResolvedPlace(
            name="Akola",
            within=("India", "Maharashtra"),
            geometry=Geometry(coordinates=[77.056016, 20.748005]),
            source=PlaceSource.ASSERTED_GEOMETRY,
        ),
        model_filled=model_filled,
        schema_context_index={
            _WEATHER: (
                "https://openagrinet.github.io/network-specs/schema/"
                "WeatherObservation/v0.1/context.jsonld"
            )
        },
        filterable=_WEATHER_FILTERABLE,
        declared=("location",),
    )


@pytest.fixture
def pack_dir(tmp_path: Path) -> Path:
    """A pack directory of the shape `DSS_SCHEMA_PACK_DIR` points at.

    The packs these tests discover, so one running mock can be asked for any
    of them — which is the point of keying scenarios off `@type`.
    """

    _write_pack(tmp_path, "WeatherObservation", "Weather")
    _write_pack(tmp_path, "MandiPrice", "Market")
    _write_pack(tmp_path, "Grievance", "Grievance")
    return tmp_path


@pytest.fixture
async def discovery(pack_dir: Path) -> HttpCapabilityDiscovery:
    """The real discovery adapter, talking to the mock in-process.

    `ASGITransport` runs the mock app with no port. The separate process is for
    running it by hand; here the same app object serves the test, so there is
    one body of mock behaviour rather than two that can disagree.

    A real `SchemaPackCache` over real pack files, not a hand-written index:
    `@context` is whatever the pack declares, read verbatim, so there is
    nothing here to keep in sync with `build_schema_context_index`.
    """

    cache = SchemaPackCache(FilesystemSchemaPackSource(root=pack_dir))
    await cache.refresh()

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    )
    return HttpCapabilityDiscovery(
        client=client,
        base_url="http://mock.test",
        schema_pack_cache=cache,
        sender_id="dss",
        network_host_id="oan-mock",
    )


async def _discover(
    discovery: HttpCapabilityDiscovery, *capabilities: str, subject_category: str
) -> ProviderQueryResult:
    return await discovery.discover(
        ProviderQuery(
            capabilities=capabilities,
            subject_category=subject_category,
            languages=("en",),
            coverage=None,
        ),
        transaction_id="9f2c1a8e-4b70-4d31-9c55-6f2e0b1d7a44",
    )


async def test_discover_returns_a_capability_the_adapter_maps(
    discovery: HttpCapabilityDiscovery,
) -> None:
    """The whole point: a provider the planner can then `/select`.

    `informationMode: OnDemand` is what makes it a capability rather than a
    Direct answer, and a resource missing it is dropped without a word — so
    this asserts the mapped result, not the response body.
    """

    result = await _discover(discovery, _WEATHER, subject_category="Weather")

    assert result.failures == ()
    capabilities = result.capabilities
    assert len(capabilities) == 1
    capability = capabilities[0]
    assert capability.capability == _WEATHER
    assert capability.provider_id == "mausamgram-mock"
    assert capability.provider_name == "IMD Mausamgram NWP"
    assert capability.resource_id == "res:mausamgram:point-forecast"
    assert capability.observed_categories == ("Weather",)


async def test_one_running_mock_answers_either_capability(
    discovery: HttpCapabilityDiscovery,
) -> None:
    """Weather and mandi from the same process, no restart between them.

    This is why scenarios are keyed off `@type` rather than a mode flag: two
    questions in one session pick different providers, and a mock needing a
    restart between them could not serve a turn that asks about both.
    """

    async def provider_for(capability: str) -> str:
        result = await _discover(discovery, capability, subject_category="Weather")
        return result.capabilities[0].provider_id

    assert await provider_for(_WEATHER) == "mausamgram-mock"
    assert await provider_for(_MANDI) == "agmarknet-mock"


async def test_mandi_discover_advertises_each_benchmark_market(
    discovery: HttpCapabilityDiscovery,
) -> None:
    """A real mandi provider advertises one resource per market, with the
    commodities it prices there. The planner echoes them back at select, which
    is what the mock matches on — so they come from the benchmark's own
    question set, and a question can never ask for a market nobody offers."""

    result = await _discover(discovery, _MANDI, subject_category="Market")

    by_market = {c.resource_id: c.advertised for c in result.capabilities}
    assert set(by_market) == {
        f"resource:mandi-price:market:{code}"
        for code in ("9001", "9002", "9003", "9004", "9005")
    }
    mumbai = by_market["resource:mandi-price:market:9001"]
    assert mumbai["market"]["marketName"] == "Mumbai APMC"
    assert {c["name"] for c in mumbai["supportedCommodities"]} == {"Potato", "Cotton"}


async def test_a_query_naming_two_capabilities_gets_both(
    discovery: HttpCapabilityDiscovery,
) -> None:
    """One ask can resolve to two `@type`s, and both must come back.

    `('Crop', 'Knowledge')` does exactly this against the real packs — it maps
    to AgricultureResource and KnowledgeAdvisory — so the DSS ORs them into
    one predicate. Answering only the first would make the turn partially
    answered for no reason a log would explain.
    """

    result = await _discover(discovery, _WEATHER, _MANDI, subject_category="Weather")

    assert {c.provider_id for c in result.capabilities} == {
        "mausamgram-mock",
        "agmarknet-mock",
    }


async def test_grievance_discover_finds_the_pmfby_and_pm_kisan_providers(
    discovery: HttpCapabilityDiscovery,
) -> None:
    result = await _discover(discovery, _GRIEVANCE, subject_category="Grievance")

    providers = {
        capability.provider_id: capability for capability in result.capabilities
    }
    assert set(providers) == {"pmfby", "pmkisan"}
    assert providers["pmfby"].resource_id == "res:pmfby:grievance"
    assert providers["pmkisan"].resource_id == "res:pmkisan:grievance"


async def test_only_the_pm_kisan_provider_advertises_an_otp_challenge(
    discovery: HttpCapabilityDiscovery,
) -> None:
    """The form flow reads `challenge` to know it must ask for an OTP first."""

    result = await _discover(discovery, _GRIEVANCE, subject_category="Grievance")

    challenged = {
        provider.provider_id
        for provider in result.capabilities
        if "challenge" in provider.advertised
    }
    assert challenged == {"pmkisan"}


async def test_the_grievance_catalog_passes_the_pack(pack_dir: Path) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    ) as client:
        response = await client.post(
            "/discover",
            json={"context": {"schemaContext": [f"grievance.jsonld#{_GRIEVANCE}"]}},
        )

    # `pack_dir` is a stub; the fixture packs are the full Grievance pack.
    errors_by_resource = {
        resource["id"]: validate_resource_attributes(
            resource["resourceAttributes"],
            root=FIXTURE_PACK_ROOT,
            pack_name="Grievance",
        ).errors
        for catalog in response.json()["message"]["catalogs"]
        for resource in catalog["resources"]
    }
    assert errors_by_resource == {
        "res:pmfby:grievance": (),
        "res:pmkisan:grievance": (),
    }


async def test_select_returns_the_values_the_composer_will_quote(
    pack_dir: Path,
) -> None:
    """The second hop: the planner selects the capability and gets values.

    Asserted through the real invocation adapter, because that is what decides
    whether the payload becomes an answer. `attributes` is what reaches the
    composer — so a body that arrives but maps to nothing would pass a looser
    test and produce an empty answer.
    """

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    )
    invocation = HttpCapabilityInvocation(
        client=client,
        base_url="http://mock.test",
        sender_id="dss",
        network_id="host.oan",
    )
    capability = build_capability(
        provider_id="mausamgram-mock",
        provider_name="IMD Mausamgram NWP",
        capability=_WEATHER,
        resource_id="res:mausamgram:point-forecast",
        observed_categories=("Weather",),
        provider_code="IMD-NWP-01",
    )

    [answer] = await invocation.select(
        capability,
        _planner_attributes(capability, {"observationType": "Forecast"}),
        "9f2c1a8e-4b70-4d31-9c55-6f2e0b1d7a44",
    )

    # provenance the answer must carry, from the request side not the response
    assert answer.provider_id == "mausamgram-mock"
    assert answer.provider_name == "IMD Mausamgram NWP"
    # and the values themselves — what the composer quotes back: the built
    # answer for this point, every parameter the pack names
    [resource] = answer.attributes["resources"]
    assert resource == {
        "id": capability.resource_id,
        **weather_answer(lon=77.056016, lat=20.748005),
    }
    assert len(resource["parameters"]) == 8


async def test_mandi_select_answers_one_price_for_the_advertised_market(
    discovery: HttpCapabilityDiscovery, pack_dir: Path
) -> None:
    """Through both hops, as a turn makes them: discover a market, then select
    it with the commodity the model picked. The planner echoes the advertised
    market, so the mock's answer is for exactly the market it offered."""

    found = await _discover(discovery, _MANDI, subject_category="Market")
    mumbai = next(
        c
        for c in found.capabilities
        if c.resource_id == "resource:mandi-price:market:9001"
    )
    attrs = build_resource_attributes(
        capability=mumbai,
        subject_category="Market",
        place=None,
        model_filled={"supportedCommodities": [{"code": "24"}]},
        schema_context_index={_MANDI: "https://example.test/MandiPrice/context"},
        filterable=("market", "supportedCommodities[].code"),
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    )
    invocation = HttpCapabilityInvocation(
        client=client,
        base_url="http://mock.test",
        sender_id="dss",
        network_id="host.oan",
    )

    [answer] = await invocation.select(mumbai, attrs, "txn-mandi")

    assert answer.attributes["resources"] == [
        {
            "id": mumbai.resource_id,
            **mandi_answer(
                commodity={"code": "24", "name": "Potato"},
                market=mumbai.advertised["market"],
            ),
        }
    ]


async def test_advisory_select_answers_with_the_questions_written_answer(
    pack_dir: Path,
) -> None:
    """The planner writes `topics` itself, from the question. The mock finds
    the benchmark question whose match words the topic holds and sends its
    hand-written answer, so the composer reads advice that fits the ask."""

    capability = build_capability(
        provider_id="kvk-advisory-mock",
        provider_name="Krishi Vigyan Kendra Advisory Service",
        capability=_ADVISORY,
        resource_id="res:kvk:crop-advisory",
    )
    attrs = build_resource_attributes(
        capability=capability,
        subject_category="Crop",
        place=None,
        model_filled={"topics": ["Ginger seed rate in Sangli"]},
        schema_context_index={_ADVISORY: "https://example.test/Advisory/context"},
        filterable=("topics",),
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    )
    invocation = HttpCapabilityInvocation(
        client=client,
        base_url="http://mock.test",
        sender_id="dss",
        network_id="host.oan",
    )

    [answer] = await invocation.select(capability, attrs, "txn-advisory")

    ginger = next(q for q in _benchmark_questions() if q["id"] == "7-1")
    assert answer.attributes["resources"] == [
        {"id": capability.resource_id, **advisory_answer(ginger["answer"])}
    ]


async def test_a_select_the_mock_cannot_answer_is_refused_and_counted(
    pack_dir: Path,
) -> None:
    """A miss must show, never be answered with the wrong data: the benchmark
    counts it and leaves the turn out of its figures. The transaction id says
    which turn missed, even with several turns in flight."""

    app = build_mock_app(pack_dir=pack_dir)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://mock.test"
    )
    invocation = HttpCapabilityInvocation(
        client=client,
        base_url="http://mock.test",
        sender_id="dss",
        network_id="host.oan",
    )
    capability = build_capability(
        provider_id="mausamgram-mock",
        provider_name="IMD Mausamgram NWP",
        capability=_WEATHER,
        resource_id="res:mausamgram:point-forecast",
    )
    attrs = _planner_attributes(capability, {})
    no_location = {k: v for k, v in attrs.items() if k != "location"}

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.select(capability, no_location, "txn-miss")

    assert failed.value.kind is ProviderFailureKind.REFUSED
    misses = (await client.get("/_bench/misses")).json()
    assert misses == {"count": 1, "transactionIds": ["txn-miss"]}


async def test_a_type_the_mock_does_not_serve_finds_nobody(
    pack_dir: Path,
) -> None:
    """A `@type` the DSS can ask for but the mock has no scenario for.

    An empty catalog, not an error — what the real network reports when no
    provider matches, and the path a `no_match` turn takes.

    `AgricultureResource` is the real case: it is the shared-fields base every
    pack `$ref`s, not a capability a provider advertises, but the capability
    index registers it anyway (see TODO.md) so a Crop question asks for it. The
    mock has nothing to answer with, which is what the network would say too.

    The pack has to be present for this to be reachable at all: the request
    builder reads `@context` from the schema-context index, so a `@type` the
    DSS does not know about raises there and never reaches the wire.
    """

    _write_pack(pack_dir, "AgricultureResource", "Crop")

    cache = SchemaPackCache(FilesystemSchemaPackSource(root=pack_dir))
    await cache.refresh()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    )
    discovery = HttpCapabilityDiscovery(
        client=client,
        base_url="http://mock.test",
        schema_pack_cache=cache,
        sender_id="dss",
        network_host_id="oan-mock",
    )

    result = await _discover(
        discovery, "openagrinet:AgricultureResource", subject_category="Weather"
    )

    assert result.capabilities == ()
    assert result.answers == ()
    assert result.failures == ()


_DESK = build_capability(
    provider_id="pmfby-grievance",
    provider_name="PMFBY Grievance Portal",
    capability="openagrinet:Grievance",
    resource_id="res:pmfby:grievance",
)
_FILING = {
    "@type": "openagrinet:Grievance",
    "scheme": {"code": "PMFBY"},
    "provider": {"id": "pmfby-grievance"},
    "applicantMobile": "9876543210",
    "grievance": {"description": "Claim for the Kharif crop loss is not paid."},
}


def _grievance_invocation(pack_dir: Path) -> HttpCapabilityInvocation:
    """One app for both calls: the mock reads back only what it filed."""

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    )
    return HttpCapabilityInvocation(
        client=client,
        base_url="http://mock.test",
        sender_id="dss",
        network_id="host.oan",
        backoff_seconds=0.0,
    )


async def test_status_reads_back_the_case_the_mock_filed(pack_dir: Path) -> None:
    invocation = _grievance_invocation(pack_dir)
    filed = await invocation.support(_DESK, _FILING, "txn-file")
    ticket = filed.attributes["case"]["ticketNo"]

    read = await invocation.status(
        _DESK,
        {"applicantMobile": "9876543210", "case": {"ticketNo": ticket}},
        "txn-check",
    )

    case = read.attributes["case"]
    assert case["ticketNo"] == ticket
    assert case["status"] == {"code": "UnderReview"}
    assert case["cropName"] == "Paddy"
    assert read.attributes["grievance"] == _FILING["grievance"]


@pytest.mark.parametrize(
    ("mobile", "ticket"),
    [
        ("9123456780", "000000000000001"),  # filed, but from another phone
        ("9876543210", "999999999999999"),  # never filed
    ],
)
async def test_status_refuses_a_case_it_does_not_hold(
    pack_dir: Path, mobile: str, ticket: str
) -> None:
    """The not-found path: a 400, which the DSS tells the farmer as no
    complaint for that ticket and phone."""

    invocation = _grievance_invocation(pack_dir)
    await invocation.support(_DESK, _FILING, "txn-file")

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.status(
            _DESK, {"applicantMobile": mobile, "case": {"ticketNo": ticket}}, "txn"
        )

    assert failed.value.kind is ProviderFailureKind.REFUSED


_PM_KISAN = build_capability(
    provider_id="pmkisan",
    provider_name="PM-KISAN Portal",
    capability="openagrinet:Grievance",
    resource_id="res:pmkisan:grievance",
)
_PM_KISAN_SCHEME = {"code": "PM-KISAN", "name": "Pradhan Mantri Kisan Samman Nidhi"}
_ENROLMENT_ID = "UP12345678A"


def _pm_kisan_filing(otp: str) -> dict:
    return {
        "@type": "openagrinet:Grievance",
        "scheme": _PM_KISAN_SCHEME,
        "provider": {"id": "pmkisan"},
        "challenge": {"response": {"method": "OTP", "value": otp}},
        "enrolmentId": _ENROLMENT_ID,
        "grievance": {"description": "Third instalment has not been credited."},
    }


def _pm_kisan_read(otp: str, filed_on: str) -> dict:
    return {
        "@type": "openagrinet:Grievance",
        "scheme": _PM_KISAN_SCHEME,
        "challenge": {"response": {"method": "OTP", "value": otp}},
        "enrolmentId": _ENROLMENT_ID,
        "case": {"filedOn": filed_on},
    }


def _init_body(attributes: dict) -> dict:
    return {
        "context": {"action": "init", "transactionId": "txn-init"},
        "message": {
            "contract": {"commitments": [{"commitmentAttributes": attributes}]}
        },
    }


def _filed_on(reply: ActionReply) -> str:
    case = reply.attributes["case"]
    assert isinstance(case, dict)
    return case["filedOn"]


async def _post_init(pack_dir: Path, attributes: dict) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    ) as client:
        return await client.post("/init", json=_init_body(attributes))


async def test_init_issues_an_otp_challenge_for_a_pm_kisan_enrolment(
    pack_dir: Path,
) -> None:
    response = await _post_init(
        pack_dir,
        {
            "@type": "openagrinet:Grievance",
            "scheme": _PM_KISAN_SCHEME,
            "enrolmentId": _ENROLMENT_ID,
        },
    )

    commitment = response.json()["message"]["contract"]["commitments"][0]
    issued = commitment["commitmentAttributes"]["challenge"]["issued"]
    assert response.status_code == 200
    assert issued["method"] == "OTP"
    assert issued["channel"] == "SMS"
    assert issued["length"] == 4
    assert issued["valueType"] == "NUMERIC"
    assert datetime.fromisoformat(issued["expiresAt"]) > datetime.now(tz=UTC)


async def test_init_refuses_a_body_with_no_enrolment(pack_dir: Path) -> None:
    response = await _post_init(
        pack_dir, {"@type": "openagrinet:Grievance", "scheme": _PM_KISAN_SCHEME}
    )

    assert response.status_code == 400


async def test_pm_kisan_support_and_status_accept_the_mock_otp(
    pack_dir: Path,
) -> None:
    invocation = _grievance_invocation(pack_dir)
    filed = await invocation.support(_PM_KISAN, _pm_kisan_filing(MOCK_OTP), "txn-file")
    filed_on = _filed_on(filed)

    read = await invocation.status(
        _PM_KISAN, _pm_kisan_read(MOCK_OTP, filed_on), "txn-check"
    )

    assert _filed_on(read) == filed_on
    assert read.attributes["enrolmentId"] == _ENROLMENT_ID


async def test_pm_kisan_support_refuses_any_other_otp(pack_dir: Path) -> None:
    invocation = _grievance_invocation(pack_dir)

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.support(_PM_KISAN, _pm_kisan_filing("9999"), "txn-file")

    assert failed.value.kind is ProviderFailureKind.REFUSED


async def test_pm_kisan_status_refuses_any_other_otp(pack_dir: Path) -> None:
    invocation = _grievance_invocation(pack_dir)
    filed = await invocation.support(_PM_KISAN, _pm_kisan_filing(MOCK_OTP), "txn-file")

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.status(
            _PM_KISAN,
            _pm_kisan_read("9999", _filed_on(filed)),
            "txn-check",
        )

    assert failed.value.kind is ProviderFailureKind.REFUSED


async def test_init_refuses_a_scheme_with_no_otp(pack_dir: Path) -> None:
    response = await _post_init(
        pack_dir,
        {
            "@type": "openagrinet:Grievance",
            "scheme": {"code": "PMFBY"},
            "enrolmentId": _ENROLMENT_ID,
        },
    )

    assert response.status_code == 400


async def test_pm_kisan_status_with_no_enrolment_finds_no_case(
    pack_dir: Path,
) -> None:
    invocation = _grievance_invocation(pack_dir)
    filed = await invocation.support(_DESK, _FILING, "txn-file")
    read = {
        key: value
        for key, value in _pm_kisan_read(MOCK_OTP, _filed_on(filed)).items()
        if key != "enrolmentId"
    }

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.status(_PM_KISAN, read, "txn-check")

    assert failed.value.kind is ProviderFailureKind.REFUSED


async def test_a_challenge_that_is_not_an_object_is_refused(pack_dir: Path) -> None:
    invocation = _grievance_invocation(pack_dir)
    filing = {**_pm_kisan_filing(MOCK_OTP), "challenge": MOCK_OTP}

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.support(_PM_KISAN, filing, "txn-file")

    assert failed.value.kind is ProviderFailureKind.REFUSED


async def test_neither_pm_kisan_reply_sends_the_otp_back(pack_dir: Path) -> None:
    invocation = _grievance_invocation(pack_dir)
    filed = await invocation.support(_PM_KISAN, _pm_kisan_filing(MOCK_OTP), "txn-file")

    read = await invocation.status(
        _PM_KISAN, _pm_kisan_read(MOCK_OTP, _filed_on(filed)), "txn-check"
    )

    assert "challenge" not in filed.attributes
    assert "challenge" not in read.attributes


_PROVIDER_NOT_FOUND = {
    "message": {
        "status": "NACK",
        "error": {
            "code": "BIZ_GENERIC_ERROR",
            "message": "No record was found for these details.",
        },
    }
}


def _support_body(channel: dict) -> dict:
    return {
        "context": {"action": "support", "transactionId": "txn-file"},
        "message": {"support": {"channels": [channel]}},
    }


@pytest.mark.parametrize(
    ("trigger", "status", "body", "retry_after"),
    [
        ("FAIL-404", 404, _PROVIDER_NOT_FOUND, None),
        (
            "FAIL-500",
            500,
            {
                "message": {
                    "status": "NACK",
                    "error": {
                        "code": "INTERNAL_ERROR",
                        "message": "The provider's system failed.",
                    },
                }
            },
            None,
        ),
        ("FAIL-429", 429, None, "30"),
        ("FAIL-403", 403, {"message": "forbidden"}, None),
    ],
)
async def test_a_trigger_value_forces_its_reply(
    pack_dir: Path,
    trigger: str,
    status: int,
    body: dict | None,
    retry_after: str | None,
) -> None:
    filing = {**_FILING, "grievance": {"description": f"{trigger} claim not paid"}}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    ) as client:
        response = await client.post("/support", json=_support_body(filing))

    assert response.status_code == status
    assert (response.json() if response.content else None) == body
    assert response.headers.get("Retry-After") == retry_after


async def _post_init_twice(
    pack_dir: Path, enrolment_id: str
) -> tuple[httpx.Response, httpx.Response]:
    attributes = {
        "@type": "openagrinet:Grievance",
        "scheme": _PM_KISAN_SCHEME,
        "enrolmentId": enrolment_id,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_mock_app(pack_dir=pack_dir)),
        base_url="http://mock.test",
    ) as client:
        first = await client.post("/init", json=_init_body(attributes))
        again = await client.post("/init", json=_init_body(attributes))
    return first, again


@pytest.mark.parametrize(
    ("trigger", "status"),
    [("RESEND404", 404), ("RESEND500", 500), ("RESEND429", 429), ("RESEND403", 403)],
)
async def test_a_resend_trigger_fails_every_init_after_the_first(
    pack_dir: Path, trigger: str, status: int
) -> None:
    first, again = await _post_init_twice(pack_dir, f"KISAN{trigger}")

    assert first.status_code == 200
    assert again.status_code == status


async def test_an_enrolment_with_no_trigger_gets_an_otp_on_every_init(
    pack_dir: Path,
) -> None:
    first, again = await _post_init_twice(pack_dir, _ENROLMENT_ID)

    assert (first.status_code, again.status_code) == (200, 200)


async def test_the_404_trigger_reaches_the_dss_as_a_refusal_with_its_body(
    pack_dir: Path,
) -> None:
    invocation = _grievance_invocation(pack_dir)

    with pytest.raises(ProviderCallFailedError) as failed:
        await invocation.support(
            _DESK,
            {**_FILING, "grievance": {"description": "FAIL-404 claim not paid"}},
            "txn-file",
        )

    assert failed.value.kind is ProviderFailureKind.REFUSED
    assert "No record was found" in (failed.value.reason or "")
