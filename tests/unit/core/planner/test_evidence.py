"""Tier 1 — assembling Evidence from what the loop's tools accumulated."""

from __future__ import annotations

import pytest

from dss.core.forms.models import FormContext, FormDefinition
from dss.core.intent.models import InteractionType, SubjectCategory
from dss.core.planner.evidence import (
    assemble_evidence,
    merge_unsettled,
    with_filed_answers,
)
from dss.core.planner.models import (
    AskEvidence,
    Attempted,
    AwaitingInput,
    Evidence,
    Failure,
    Result,
    SourceKind,
)
from dss.core.provider_discovery.models import DiscoveredAnswer
from dss.core.settlement.models import (
    AskSettlement,
    AskSlot,
    Frame,
    Missing,
    NeedsClarification,
    Settled,
    Slot,
)
from tests.support.asks import an_ask
from tests.support.evidence import attempted


def _results(evidence: Evidence) -> list[Result]:
    """Every result, in ask order — first-seen order too, for these tests."""

    return [
        result
        for entry in evidence.ask_evidences
        if isinstance(outcome := entry.outcome, Attempted)
        for result in outcome.results
    ]


# One answer per capability this change touches. `attributes` holds a
# resource's `resourceAttributes` verbatim (see the adapter, which reads
# exactly that key off the wire), so these mirror the shapes network-specs
# publishes — WeatherObservation from fixtures/select_response.json, the rest
# from each pack's examples/.
#
# The four have nothing in common past the JSON-LD envelope: MandiPrice nests
# under `prices`, KnowledgeAdvisory carries `recommendations[]`,
# WeatherObservation `parameters[]`, AgricultureFacility `services[]`. That is
# the point of these cases — assembly reads none of it, so a capability the
# DSS has never seen still assembles.

MANDI_PRICE = DiscoveredAnswer(
    provider_id="agmarknet",
    provider_name="Agmarknet",
    capability="openagrinet:MandiPrice",
    resource_id="res:agmarknet:daily-price:2026-08-25",
    attributes={
        "commodity": {"code": "PADDY", "name": "Paddy"},
        "prices": {"modal": 2200, "unit": "INR/quintal"},
    },
    validity=None,
)

KNOWLEDGE_ADVISORY = DiscoveredAnswer(
    provider_id="krishi-kb",
    provider_name="Krishi Knowledge Base",
    capability="openagrinet:KnowledgeAdvisory",
    resource_id="res:krishi-kb:crop-advisory:cotton",
    attributes={
        "topics": ["Early-season cotton management"],
        "recommendations": [
            {
                "action": "Inspect seedlings",
                "message": "Inspect the field twice each week during establishment.",
                "language": "en",
                "priority": "Normal",
            }
        ],
        # Stays in `attributes` as well as promoted — Result.data is verbatim.
        "source": {
            "sourceId": "participant:agriculture-knowledge-provider",
            "sourceName": "Agriculture Knowledge Provider",
            "sourceUri": "https://knowledge.example.org",
        },
    },
    validity=None,
    source_id="participant:agriculture-knowledge-provider",
    source_name="Agriculture Knowledge Provider",
    source_url="https://knowledge.example.org",
)

WEATHER_OBSERVATION = DiscoveredAnswer(
    provider_id="aws-network",
    provider_name="Automatic Weather Station Network",
    capability="openagrinet:WeatherObservation",
    resource_id="res:aws-network:observation:ahilyanagar",
    attributes={
        "observationType": "Forecast",
        "source": {"sourceId": "mausamgram", "sourceName": "IMD Mausamgram NWP"},
        "parameters": [
            {
                "parameter": "Rainfall",
                "aggregation": "Total",
                "unit": "mm",
                "value": 0.84,
            }
        ],
    },
    validity=None,
    source_id="mausamgram",
    source_name="IMD Mausamgram NWP",
)

AGRICULTURE_FACILITY = DiscoveredAnswer(
    provider_id="agri-common-services",
    provider_name="Agriculture Common Services Provider",
    capability="openagrinet:AgricultureFacility",
    resource_id="res:agri-common-services:facility:soil-testing",
    attributes={
        "facilityType": "SoilTestingFacility",
        "address": {
            "addressLocality": "Ahilyanagar",
            "addressRegion": "Maharashtra",
            "addressCountry": "IN",
        },
        "services": [{"code": "SOIL_TESTING", "name": "Soil sample testing"}],
        "source": {
            "sourceId": "provider:agriculture-common-services",
            "sourceName": "Agriculture Common Services Provider",
        },
    },
    validity=None,
    source_id="provider:agriculture-common-services",
    source_name="Agriculture Common Services Provider",
)

PRICE_ASK = an_ask(
    agriculture_subjects="paddy",
    subject_categories=SubjectCategory.MARKET,
    interaction_type=InteractionType.OBSERVE,
)


@pytest.mark.parametrize(
    "answer",
    [MANDI_PRICE, KNOWLEDGE_ADVISORY, WEATHER_OBSERVATION, AGRICULTURE_FACILITY],
    ids=lambda answer: answer.capability.split(":")[-1],
)
def test_one_answer_becomes_one_source_and_one_result(
    answer: DiscoveredAnswer,
) -> None:
    """Every capability assembles the same way. ``Result.data`` is the pack's
    ``resourceAttributes`` verbatim — assembly does not read, reshape or
    validate them."""

    evidence = assemble_evidence([(0, answer)], asks=(PRICE_ASK,))

    assert len(evidence.sources) == 1
    source = evidence.sources[0]
    assert source.id == "1"
    assert source.name == (answer.source_name or answer.provider_name)
    assert source.kind is SourceKind.PROVIDER
    assert source.url == answer.source_url

    [result] = _results(evidence)
    assert result.ask_id == 0
    assert result.source == source
    assert result.data == answer.attributes


# The turn's third ask. The second was not passed on, so no ask has id 1.
ADVISORY_ASK = an_ask(
    id=2,
    agriculture_subjects="paddy",
    subject_categories=SubjectCategory.CROP,
    interaction_type=InteractionType.ADVISE,
)


def test_one_provider_answering_two_asks_is_one_source() -> None:
    """A provider is cited by name, so answering twice does not make it two
    sources — but it is still two results, one per ask."""

    second_ask_answer = DiscoveredAnswer(
        provider_id=MANDI_PRICE.provider_id,
        provider_name=MANDI_PRICE.provider_name,
        capability=MANDI_PRICE.capability,
        resource_id="res:agmarknet:daily-price:2026-08-26",
        attributes={"prices": {"modal": 2250}},
        validity=None,
    )

    evidence = assemble_evidence(
        [(0, MANDI_PRICE), (2, second_ask_answer)],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    assert [source.id for source in evidence.sources] == ["1"]
    assert [result.source.id for result in _results(evidence)] == ["1", "1"]
    assert [result.ask_id for result in _results(evidence)] == [0, 2]


def test_two_providers_are_numbered_in_first_seen_order() -> None:
    """The numbers are what a claim cites, so they follow the order results
    came back, not provider id or name."""

    evidence = assemble_evidence(
        [(0, MANDI_PRICE), (2, KNOWLEDGE_ADVISORY)],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    assert [(source.id, source.name) for source in evidence.sources] == [
        ("1", "Agmarknet"),  # no source block — falls back to the provider
        ("2", "Agriculture Knowledge Provider"),
    ]
    assert [result.source.id for result in _results(evidence)] == ["1", "2"]


def test_no_answers_assembles_empty_evidence() -> None:
    """The loop ended without a single result, so there is nothing to answer
    from."""

    evidence = assemble_evidence([], asks=(PRICE_ASK,))

    assert evidence.sources == ()
    assert evidence.has_any_result is False


def test_a_direct_answer_reaches_the_evidence() -> None:
    """A Direct answer needs no ``select`` call — its values are already in
    the catalog — so it never lands in ``raw_answers``. It was therefore
    dropped: shown to the planner, which is told not to answer, and never
    passed to the composer, so the farmer got nothing while the answer sat
    in the prompt."""

    evidence = assemble_evidence(
        [], direct_answers=[(0, MANDI_PRICE)], asks=(PRICE_ASK,)
    )

    assert [source.name for source in evidence.sources] == ["Agmarknet"]
    [result] = _results(evidence)
    assert result.data == MANDI_PRICE.attributes


def test_every_ask_gets_its_own_evidence_in_ask_order() -> None:
    """Answered or not, every ask is listed, so a reader never looks it up
    again in the intent."""

    evidence = assemble_evidence([(2, MANDI_PRICE)], asks=(PRICE_ASK, ADVISORY_ASK))

    assert [entry.ask for entry in evidence.ask_evidences] == [
        PRICE_ASK,
        ADVISORY_ASK,
    ]
    assert [entry.is_served for entry in evidence.ask_evidences] == [False, True]


def test_results_and_failures_sit_under_the_ask_they_are_about() -> None:
    failure = Failure(
        ask_id=0,
        capability="openagrinet:MandiPrice",
        reason="too many requests",
        retryable=True,
    )

    evidence = assemble_evidence(
        [(2, MANDI_PRICE)],
        failures=[failure],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    price, advisory = map(attempted, evidence.ask_evidences)
    assert price == Attempted(results=(), failures=(failure,))
    assert [result.ask_id for result in advisory.results] == [2]
    assert advisory.failures == ()


@pytest.mark.parametrize("ask_id", [1, -1])
def test_a_result_for_an_ask_the_turn_lacks_is_refused(ask_id: int) -> None:
    """Every producer keeps the index in range, so one outside it is a bug.
    Dropping the result instead would quietly turn the turn into no_match."""

    with pytest.raises(ValueError, match=f"ask {ask_id} "):
        assemble_evidence([(ask_id, MANDI_PRICE)], asks=(PRICE_ASK,))


GRIEVANCE_FORM = FormDefinition(
    context=FormContext(scheme="PMFBY", category="Grievance", action="support"),
    fields=(),
)


def test_a_form_ask_awaits_input() -> None:
    evidence = assemble_evidence([], asks=(PRICE_ASK,), awaiting={0: GRIEVANCE_FORM})

    assert evidence.ask_evidences[0].outcome == AwaitingInput(form=GRIEVANCE_FORM)


def test_a_served_ask_is_attempted() -> None:
    evidence = assemble_evidence([(0, MANDI_PRICE)], asks=(PRICE_ASK,))

    assert evidence.ask_evidences[0].outcome == Attempted(
        results=tuple(_results(evidence)), failures=()
    )


def test_a_form_ask_with_a_result_is_refused() -> None:
    """An ask waits on the farmer or was served, never both."""

    with pytest.raises(ValueError, match="ask 0"):
        assemble_evidence(
            [(0, MANDI_PRICE)],
            asks=(PRICE_ASK,),
            awaiting={0: GRIEVANCE_FORM},
        )


def test_an_ask_that_awaits_a_form_is_not_an_unserved_ask() -> None:
    """Not served, but not a gap to apologise for either: the farmer fills in
    the form next."""

    evidence = assemble_evidence(
        [], asks=(PRICE_ASK, ADVISORY_ASK), awaiting={0: GRIEVANCE_FORM}
    )

    assert [entry.ask for entry in evidence.unserved_asks] == [ADVISORY_ASK]
    assert evidence.awaiting_forms == (GRIEVANCE_FORM,)


def test_a_form_for_an_ask_the_turn_lacks_is_refused() -> None:
    with pytest.raises(ValueError, match="ask 3 "):
        assemble_evidence([], asks=(PRICE_ASK,), awaiting={3: GRIEVANCE_FORM})


def test_a_failure_for_an_ask_the_turn_lacks_is_refused() -> None:
    failure = Failure(
        ask_id=2, capability="MandiPrice", reason="timeout", retryable=True
    )

    with pytest.raises(ValueError, match="ask 2 "):
        assemble_evidence([], failures=[failure], asks=(PRICE_ASK,))


def test_a_direct_answer_and_a_selected_one_share_a_source() -> None:
    """Both are ``DiscoveredAnswer``s from the same provider, so they cite as
    one source — the same rule as two selected answers."""

    evidence = assemble_evidence(
        [(2, MANDI_PRICE)],
        direct_answers=[(0, MANDI_PRICE)],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    assert [source.id for source in evidence.sources] == ["1"]
    assert [result.ask_id for result in _results(evidence)] == [0, 2]


def test_failures_are_carried_onto_the_evidence() -> None:
    """The composer must be able to say "we could not reach Agmarknet" rather
    than "nobody serves this" — the same empty result, two very different
    things to tell a farmer."""

    failure = Failure(
        ask_id=0,
        capability="openagrinet:MandiPrice",
        reason="too many requests",
        retryable=True,
    )

    evidence = assemble_evidence([], failures=[failure], asks=(PRICE_ASK,))

    assert evidence.ask_evidences[0].outcome == Attempted(
        results=(), failures=(failure,)
    )


def test_the_originator_outranks_the_provider_that_served_it() -> None:
    """A provider may relay someone else's data: the farmer is told who
    produced the fact, not which participant it arrived through."""

    evidence = assemble_evidence([(0, WEATHER_OBSERVATION)], asks=(PRICE_ASK,))

    assert evidence.sources[0].name == "IMD Mausamgram NWP"
    assert WEATHER_OBSERVATION.provider_name == "Automatic Weather Station Network"


def test_a_source_uri_becomes_the_citation_url() -> None:
    evidence = assemble_evidence(
        [(ADVISORY_ASK.id, KNOWLEDGE_ADVISORY)], asks=(ADVISORY_ASK,)
    )

    assert evidence.sources[0].url == "https://knowledge.example.org"


def test_an_answer_without_a_source_block_falls_back_to_the_provider() -> None:
    """`source` is optional on every pack that declares it, so the provider
    name stays the floor — a citation is never left blank."""

    evidence = assemble_evidence([(0, MANDI_PRICE)], asks=(PRICE_ASK,))

    assert evidence.sources[0].name == "Agmarknet"
    assert evidence.sources[0].url is None


def test_one_provider_relaying_two_originators_is_two_sources() -> None:
    """Keying on the provider alone let the first answer name both, so the
    second ask's results cited the wrong organisation."""

    relayed = DiscoveredAnswer(
        provider_id=WEATHER_OBSERVATION.provider_id,
        provider_name=WEATHER_OBSERVATION.provider_name,
        capability=WEATHER_OBSERVATION.capability,
        resource_id="res:aws-network:observation:pune",
        attributes={"parameters": []},
        validity=None,
        source_id="skymet",
        source_name="Skymet",
    )

    evidence = assemble_evidence(
        [(0, WEATHER_OBSERVATION), (2, relayed)],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    assert [(s.id, s.name) for s in evidence.sources] == [
        ("1", "IMD Mausamgram NWP"),
        ("2", "Skymet"),
    ]
    assert [result.source.id for result in _results(evidence)] == ["1", "2"]


def test_two_providers_relaying_one_originator_stay_two_sources() -> None:
    """`sourceId` is provider-scoped — nothing in the network makes it
    globally unique — so merging across providers would assert an identity
    the DSS cannot verify."""

    other_provider = DiscoveredAnswer(
        provider_id="imd-direct",
        provider_name="IMD Direct",
        capability=WEATHER_OBSERVATION.capability,
        resource_id="res:imd-direct:observation:pune",
        attributes={"parameters": []},
        validity=None,
        source_id=WEATHER_OBSERVATION.source_id,
        source_name=WEATHER_OBSERVATION.source_name,
    )

    evidence = assemble_evidence(
        [(0, WEATHER_OBSERVATION), (2, other_provider)],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    assert [s.id for s in evidence.sources] == ["1", "2"]
    assert [s.name for s in evidence.sources] == ["IMD Mausamgram NWP"] * 2


def test_the_same_originator_twice_from_one_provider_is_one_source() -> None:
    second = DiscoveredAnswer(
        provider_id=WEATHER_OBSERVATION.provider_id,
        provider_name=WEATHER_OBSERVATION.provider_name,
        capability=WEATHER_OBSERVATION.capability,
        resource_id="res:aws-network:observation:nashik",
        attributes={"parameters": []},
        validity=None,
        source_id=WEATHER_OBSERVATION.source_id,
        source_name=WEATHER_OBSERVATION.source_name,
    )

    evidence = assemble_evidence(
        [(0, WEATHER_OBSERVATION), (2, second)],
        asks=(PRICE_ASK, ADVISORY_ASK),
    )

    assert [s.id for s in evidence.sources] == ["1"]
    assert [result.source.id for result in _results(evidence)] == ["1", "1"]


_RAIN = an_ask(
    subject_categories=SubjectCategory.WEATHER,
    interaction_type=InteractionType.OBSERVE,
)
_POTATO = an_ask(
    id=1,
    subject_categories=SubjectCategory.CROP,
    interaction_type=InteractionType.ADVISE,
    agriculture_subjects="potato",
)
_NEEDS_PLACE = NeedsClarification(open_slots=(Slot(AskSlot.PLACE, Missing()),))
_SETTLED = Settled(Frame(slots=()))
_RAIN_WAITS_POTATO_SETTLED = (
    AskSettlement(_RAIN, _NEEDS_PLACE),
    AskSettlement(_POTATO, _SETTLED),
)


def test_merge_keeps_the_farmers_order() -> None:
    """The settled asks were worked on as their own intent; each comes back
    beside the unsettled ones, where the farmer put it, whatever order the
    evidence arrives in."""

    onion = an_ask(id=2, subject_categories=SubjectCategory.MARKET)
    potato_evidence = AskEvidence(
        ask=_POTATO, outcome=Attempted(results=(), failures=())
    )
    onion_evidence = AskEvidence(ask=onion, outcome=Attempted(results=(), failures=()))
    settled = Evidence(ask_evidences=(onion_evidence, potato_evidence))

    merged = merge_unsettled(
        (*_RAIN_WAITS_POTATO_SETTLED, AskSettlement(onion, _SETTLED)),
        settled=settled,
    )

    assert merged.ask_evidences == (
        AskEvidence(ask=_RAIN, outcome=_NEEDS_PLACE),
        potato_evidence,
        onion_evidence,
    )


def test_merge_refuses_a_settled_ask_without_evidence() -> None:
    """The only evidence is for another ask: potato would get no answer."""

    rain_evidence = AskEvidence(ask=_RAIN, outcome=Attempted(results=(), failures=()))
    settled = Evidence(ask_evidences=(rain_evidence,))

    with pytest.raises(ValueError, match="no evidence for settled ask 1"):
        merge_unsettled(_RAIN_WAITS_POTATO_SETTLED, settled=settled)


def test_a_filed_form_joins_the_evidence_after_its_sources() -> None:
    """A text journey's form is filed in code, not by the planner. Its answer
    is cited after the planner's sources, so no number is used twice."""

    planned = assemble_evidence([(0, MANDI_PRICE)], asks=(PRICE_ASK,))

    evidence = with_filed_answers(planned, [(ADVISORY_ASK, KNOWLEDGE_ADVISORY)])

    assert [source.id for source in evidence.sources] == ["1", "2"]
    assert [result.ask_id for result in _results(evidence)] == [0, 2]


def test_a_filed_answer_replaces_the_empty_entry_for_its_ask() -> None:
    planned = assemble_evidence([], asks=(PRICE_ASK,))

    evidence = with_filed_answers(planned, [(PRICE_ASK, MANDI_PRICE)])

    (entry,) = evidence.ask_evidences
    assert entry.is_served
