"""Tier 3 — the runner releasing the composer's answer as it is written.

There is one composer and it streams; `test_orchestrator.py` covers the
pipeline's control flow, and this file covers what streaming adds to it: a
`ClaimDelta` per piece, the finished `Claim` behind them, and what happens when
a turn is abandoned or the model drops part way through.

The composer is a fake async generator; everything below it is faked exactly as
in `test_orchestrator.py`, which this borrows its fixtures from.
"""

from __future__ import annotations

import pytest

from dss.adapters.llm.stub import StubLLM
from dss.adapters.sinks.memory import MemoryTurnSink
from dss.config.clarification_text_loader import load_clarification_text
from dss.core.channel.service import answer_for_session_busy
from dss.core.forms.registry import FormRegistry
from dss.core.planner.models import Identity
from dss.core.provider_discovery.models import DiscoveryResult
from dss.core.shared.models import (
    Claim,
    ClaimDelta,
    TextBlock,
    TextQuery,
    TurnFinished,
    TurnStarted,
    TurnStatus,
    UserTurn,
)
from dss.core.stream_response.service import build_stream_response
from dss.core.translation.service import EdgeTranslation
from dss.orchestration.orchestrator import Components, Orchestrator, TextPath
from dss.orchestration.redaction import pass_through
from dss.orchestration.session import NoSessionStore
from tests.integration.orchestration.test_orchestrator import (
    _ANSWERED_EVIDENCE,
    _PUNE_MATCH,
    _ctx,
    _FakeCompose,
    _FakeDiscovery,
    _FakeIntentLLM,
    _FakeModerationLLM,
    _FakePlan,
    _one_ask,
    _served_discovery,
    _Telemetry,
    _turn,
)
from tests.support.discovery import a_discovery
from tests.support.fakes import (
    FakeAreaLookup,
    FakeLocalizer,
    FakePromptProvider,
    FakeSchemeCatalog,
)
from tests.support.settlement import settles_every_ask
from tests.support.text_filing import files_nothing
from tests.support.turn_events import assert_well_formed

CHUNKS = ("Wheat is ", "2,2", "75 Rs [1].")
WHOLE = "Wheat is 2,275 Rs [1]."


def _build(
    *,
    compose: _FakeCompose | None = None,
    discovery: DiscoveryResult | None = None,
) -> tuple[Orchestrator, MemoryTurnSink]:
    turns = MemoryTurnSink()
    text_path = TextPath(
        intent_llm=_FakeIntentLLM(_one_ask()),
        moderation_llm=_FakeModerationLLM(),
        prompts=FakePromptProvider(),
        policies=[],
        scheme_catalog=FakeSchemeCatalog(),
        nearest_max_km=50.0,
        components=Components(
            redact=pass_through,
            discover=_FakeDiscovery(discovery or _served_discovery()),
            plan=_FakePlan(_ANSWERED_EVIDENCE),
            compose=compose or _FakeCompose(WHOLE, chunks=CHUNKS),
            localize=FakeLocalizer(),
        ),
        turns=turns,
        telemetry=_Telemetry(),
        area_lookup=FakeAreaLookup({"pune": [_PUNE_MATCH]}),
        clarification_text=load_clarification_text(),
        edge_translation=EdgeTranslation(routes={}),
        forms=FormRegistry(),
        settle_asks=settles_every_ask,
        file_text_forms=files_nothing,
    )
    orch = Orchestrator(
        paths={TextQuery: text_path},
        session_busy_answer=answer_for_session_busy(load_clarification_text()),
        sessions=NoSessionStore(),
    )
    return orch, turns


async def _collect(orch: Orchestrator, turn: UserTurn | None = None):
    events = [event async for event in orch.run(turn or _turn(), _ctx())]
    assert_well_formed(events)
    return events


async def test_the_answer_leaves_in_pieces_before_the_turn_finishes() -> None:
    """The point of the whole feature: words are out while the rest is still
    being written, rather than all arriving with the terminal event."""

    events = await _collect(_build()[0])

    assert [type(e).__name__ for e in events] == [
        "TurnStarted",
        "ClaimDelta",
        "ClaimDelta",
        "ClaimDelta",
        "Claim",
        "TurnFinished",
    ]


async def test_the_pieces_join_back_to_the_answer_that_is_recorded() -> None:
    """What the farmer read as it arrived and what the turn is stored as must be
    the same words — otherwise the stream showed something the record denies."""

    orch, turns = _build()

    events = await _collect(orch)

    streamed = "".join(e.text for e in events if isinstance(e, ClaimDelta))
    claim = next(e for e in events if isinstance(e, Claim))
    finished = events[-1]
    assert streamed == WHOLE
    assert isinstance(claim.content, TextBlock)
    assert claim.content.text == WHOLE
    assert finished.content[0].text == WHOLE
    assert turns.records["t1"].finished == finished


async def test_a_refused_turn_never_reaches_the_composer() -> None:
    """A no-match is a fixed reply, not something the model writes, so there is
    nothing to release early — and the composer must not be spent on one."""

    compose = _FakeCompose(WHOLE, chunks=CHUNKS)
    empty = a_discovery()
    orch, _ = _build(compose=compose, discovery=empty)

    events = await _collect(orch)

    assert events[-1].outcome.status is TurnStatus.NO_MATCH
    assert not any(isinstance(e, ClaimDelta) for e in events)
    assert compose.calls == 0


async def test_a_failure_part_way_through_leaves_the_pieces_already_sent() -> None:
    """No retry and no rollback: the runner cannot un-send them. It propagates,
    and the transport turns it into a failed turn."""

    orch, _ = _build(compose=_FakeCompose(WHOLE, chunks=CHUNKS, fail_after=2))
    seen = []

    with pytest.raises(RuntimeError, match="stream dropped"):
        async for event in orch.run(_turn(), _ctx()):
            seen.append(event)

    assert [e.text for e in seen if isinstance(e, ClaimDelta)] == ["Wheat is ", "2,2"]
    assert not any(isinstance(e, TurnFinished) for e in seen)
    assert isinstance(seen[0], TurnStarted)


async def test_abandoning_the_turn_closes_the_composer() -> None:
    """A client that disconnects mid-answer closes the runner's stream; that has
    to reach the composer, and through it the model. `async for` does not
    propagate a close on its own, so without `aclosing` here the model's
    connection is left to the garbage collector."""

    compose = _FakeCompose(WHOLE, chunks=CHUNKS)
    orch, _ = _build(compose=compose)

    events = orch.run(_turn(), _ctx())
    async for event in events:
        if isinstance(event, ClaimDelta):
            break  # the client hangs up part-way through the answer
    await events.aclose()

    assert compose.closed, "the composer was left open"


async def test_the_real_component_streams_through_the_runner() -> None:
    """Everything above fakes the composer. This one wires the real
    `build_stream_response` over a stub model, so the chain from the component
    to the event stream is exercised rather than assumed."""

    chunks = ("Wheat is ", "2,275 Rs [1].")
    orch, _ = _build()
    text_path = TextPath(
        intent_llm=_FakeIntentLLM(_one_ask()),
        moderation_llm=_FakeModerationLLM(),
        prompts=FakePromptProvider(),
        policies=[],
        scheme_catalog=FakeSchemeCatalog(),
        nearest_max_km=50.0,
        components=Components(
            redact=pass_through,
            discover=_FakeDiscovery(_served_discovery()),
            plan=_FakePlan(_ANSWERED_EVIDENCE),
            compose=build_stream_response(
                identity=Identity(
                    name="Kisan Mitra",
                    persona="A calm, practical farm advisor.",
                    boundaries="Never gives financial advice.",
                ),
                llm=StubLLM(text_chunks=chunks),
                prompts=FakePromptProvider(),
            ),
            localize=FakeLocalizer(),
        ),
        turns=MemoryTurnSink(),
        telemetry=_Telemetry(),
        area_lookup=FakeAreaLookup({"pune": [_PUNE_MATCH]}),
        clarification_text=load_clarification_text(),
        edge_translation=EdgeTranslation(routes={}),
        forms=FormRegistry(),
        settle_asks=settles_every_ask,
        file_text_forms=files_nothing,
    )
    orch = Orchestrator(
        paths={TextQuery: text_path},
        session_busy_answer=answer_for_session_busy(load_clarification_text()),
        sessions=NoSessionStore(),
    )

    events = await _collect(orch)

    streamed = "".join(e.text for e in events if isinstance(e, ClaimDelta))
    assert streamed == "Wheat is 2,275 Rs. [1]"
    assert events[-1].content[0].text == streamed
