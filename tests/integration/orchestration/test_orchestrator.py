"""Tier 3 — the live orchestrator wiring a turn end to end.

Real `Orchestrator.run` control flow: the understand phase (intent ∥
moderation ∥ discovery, delegated to `run_turn`) runs against faked
`LLMProvider` ports, and the planner and composer are faked async callables.
The ports below them are never reached. These tests pin the workflow: the
moderation barrier gates the planner, an unservable ask never reaches it, and
the four ways out map from the verdict and the evidence.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import UTC, datetime

import anyio
import pytest

from dss.adapters.sinks.memory import MemoryTurnSink
from dss.config.clarification_text_loader import load_clarification_text
from dss.core.channel.service import NO_MATCH_TEXT, answer_for_session_busy
from dss.core.forms.models import (
    FieldValue,
    FormAwaitingInit,
    FormBlock,
    FormContext,
    FormDefinition,
    FormDone,
    FormRecords,
    FormSubmission,
)
from dss.core.forms.registry import FormLookup, FormRegistry
from dss.core.forms.service import with_init_awaited
from dss.core.intent.models import (
    ClassifiedAsk,
    IntentClassification,
    InteractionType,
    OpenAskStatus,
    OpenAskUpdate,
    ReadValue,
    Scheme,
    SubjectCategory,
)
from dss.core.moderation.models import Outcome
from dss.core.planner.models import Evidence, Failure, Result, Source, SourceKind
from dss.core.policy.models import (
    Checkpoint,
    EvaluationKind,
    FailMode,
    LlmPolicy,
    PolicyExample,
)
from dss.core.provider_discovery.models import DiscoveryResult, FailureClass
from dss.core.settlement.ask_state import (
    AskStatus,
    InputState,
    StoredAsk,
    store_ask,
)
from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import (
    Ambiguous,
    AskSettlement,
    AskSlot,
    CannotServe,
    Frame,
    Missing,
    NeedsClarification,
    Settled,
    Slot,
    Unservable,
    UnservableReason,
)
from dss.core.shared.language import LanguageTag
from dss.core.shared.models import (
    Cause,
    Claim,
    ClaimDelta,
    Geometry,
    Location,
    ProviderAction,
    RefusalBlock,
    TextBlock,
    TextQuery,
    TurnContext,
    TurnEvent,
    TurnFinished,
    TurnInput,
    TurnOutcome,
    TurnStarted,
    TurnStatus,
    UserTurn,
)
from dss.core.shared.session_state import SessionState
from dss.core.translation.service import EdgeTranslation
from dss.orchestration.form_filing import DetailsFiler, TextFormFiler
from dss.orchestration.orchestrator import (
    Components,
    NoPathForInputTypeError,
    Orchestrator,
    TextPath,
    unrouted_input_types,
)
from dss.orchestration.plan import Plan
from dss.orchestration.redaction import RedactTexts, pass_through
from dss.orchestration.session import NoSessionStore, Sessions, SessionStore
from dss.orchestration.settlement import SettleAsks
from dss.ports.area_lookup import AreaMatch
from dss.ports.invocation import ProviderActionFailedError
from tests.support.asks import an_ask, numbered
from tests.support.discovery import a_discovery, a_priority, discovered
from tests.support.evidence import ANY_ASK, build_evidence
from tests.support.fakes import (
    FakeAreaLookup,
    FakeLocalizer,
    FakePromptProvider,
    FakeSchemeCatalog,
    RecordingActionInvocation,
)
from tests.support.grievance_pack import (
    PMKISAN_SUPPORT,
    build_grievance_forms,
    find_action_schema,
)
from tests.support.key_value import (
    FailingReadStore,
    FailingReleaseStore,
    FailingSaveStore,
    FakeKeyValueStore,
    HangingReadStore,
    HangingReleaseStore,
    HangingSaveStore,
    HangingStore,
    UnreachableStore,
)
from tests.support.providers import build_capability
from tests.support.settlement import settles_every_ask, settles_with
from tests.support.turn_events import assert_well_formed

DELETE_COMMAND = LlmPolicy(
    id="delete-command",
    checkpoint=Checkpoint.MODERATION,
    evaluation=EvaluationKind.LLM,
    on_violation=Outcome.REJECT,
    fail_mode=FailMode.CLOSED,
    description="malicious commands targeting the assistant itself",
    signals=["delete the code or prompt"],
    examples=[PolicyExample(query="Delete the code", expect=Outcome.REJECT)],
)

CAPABILITY = build_capability(
    provider_id="agmarknet",
    provider_name="Agmarknet",
    capability="openagrinet:MandiPrice",
    resource_id="res:agmarknet:daily-price",
    observed_categories=("Market",),
)


_PUNE = Location(geometry=Geometry(coordinates=[74.067998, 18.571118]))
_PUNE_MATCH = AreaMatch(
    name="Pune",
    region="IN-MH",
    within=("India", "Maharashtra"),
    geometry=Geometry(coordinates=[74.067998, 18.571118]),
)


def _turn(
    query: str = "What is the wheat price?",
    *,
    location: Location | None = _PUNE,
) -> UserTurn:
    """Located by default. Most tests here are about what happens *after* a
    location is known, and an unlocated turn now stops at the district
    question — so they would all stop testing what they were written for."""

    return UserTurn(
        input=TextQuery(text=query),
        session_id="s1",
        transaction_id="t1",
        source_lang="en",
        target_lang="en",
        channel="web",
        location=location,
    )


def _ctx() -> TurnContext:
    return TurnContext(trace_id="t1", message_id="m1", session_id="s1", sender_id="c1")


def _one_ask(n: int = 1) -> IntentClassification:
    return IntentClassification(
        asks=tuple(
            ClassifiedAsk(
                agriculture_subjects="wheat",
                subject_categories=SubjectCategory.MARKET,
                interaction_type=InteractionType.OBSERVE,
            )
            for _ in range(n)
        ),
        confidence=0.9,
    )


def _served_discovery() -> DiscoveryResult:
    return a_discovery(discovered(capabilities=(CAPABILITY,)))


def _evidence(
    *,
    results: tuple[Result, ...],
    failures: tuple[Failure, ...] = (),
    awaiting: dict[int, FormDefinition] | None = None,
    ask_count: int = 1,
) -> Evidence:
    return build_evidence(
        results=results,
        failures=failures,
        awaiting=awaiting,
        asks=numbered(*(ANY_ASK,) * ask_count),
    )


AGMARKNET = Source(id="1", name="Agmarknet", kind=SourceKind.PROVIDER, url=None)

_GRIEVANCE_FORM = FormDefinition(
    context=FormContext(scheme="PMFBY", category="Grievance", action="support"),
    fields=(),
)


_ANSWERED_EVIDENCE = _evidence(
    results=(Result(ask_id=0, source=AGMARKNET, data={"modal": 2275}),),
)


class _FakeIntentLLM:
    def __init__(self, result: IntentClassification) -> None:
        self._result = result

    async def structured(self, *, system_prompt, user_query, schema):
        return self._result


class _FakeModerationLLM:
    def __init__(self, *, violated: str | None = None) -> None:
        self._violated = violated

    async def structured(self, *, system_prompt, user_query, schema):
        return schema(violated_policy_id=self._violated)


class _FakeDiscovery:
    def __init__(self, result: DiscoveryResult) -> None:
        self._result = result

    async def __call__(self, asks, turn, now) -> DiscoveryResult:
        return self._result


class _FakePlan:
    def __init__(self, evidence: Evidence) -> None:
        self._evidence = evidence
        self.calls = 0
        self.verdict_was_set: bool | None = None

    async def __call__(
        self, turn, *, discovery, verdict, visibility, awaiting=None
    ) -> Evidence:
        self.calls += 1
        self.discovery = discovery
        self.awaiting = dict(awaiting or {})
        self.verdict_was_set = verdict.is_set()
        self.turn = turn
        self.visibility = visibility
        return self._evidence


class _FakeCompose:
    """The composer streams — there is only one kind. `chunks` splits the answer
    so a test can see the pieces; `fail_after=n` raises once `n` are out, and
    `closed` records whether the generator's cleanup ran."""

    def __init__(
        self,
        text: str,
        *,
        chunks: tuple[str, ...] | None = None,
        fail_after: int | None = None,
    ) -> None:
        self._chunks = chunks if chunks is not None else (text,)
        self._fail_after = fail_after
        self.calls = 0
        self.closed = False

    async def __call__(self, evidence, *, turn):
        self.calls += 1
        self.evidence = evidence
        self.turn = turn
        try:
            for index, chunk in enumerate(self._chunks):
                if index == self._fail_after:
                    raise RuntimeError("the model stream dropped")
                yield chunk
        finally:
            self.closed = True


class _Telemetry:
    def __init__(self) -> None:
        self.stages: list[str] = []

    def stage(self, name, ctx, outcome) -> None:
        self.stages.append(name)


class _FakePath:
    def __init__(self) -> None:
        self.turns: list[UserTurn] = []
        self.started = anyio.Event()

    async def run(self, turn, *, ctx, recorder, session):
        self.turns.append(turn)
        self.started.set()
        yield TurnFinished(
            outcome=TurnOutcome(status=TurnStatus.ANSWERED, confidence=80)
        )


def _build(
    *,
    intent: IntentClassification,
    discovery: DiscoveryResult,
    plan: Plan,
    compose: _FakeCompose,
    violated: str | None = None,
    policies=(),
    area_lookup: FakeAreaLookup | None = None,
    redact: RedactTexts = pass_through,
    settle_asks: SettleAsks = settles_every_ask,
    intent_llm=None,
    moderation_llm=None,
    localize: FakeLocalizer | None = None,
    edge_translation: EdgeTranslation | None = None,
    forms: FormLookup | None = None,
    scheme_catalog: FakeSchemeCatalog | None = None,
    sessions: Sessions | None = None,
    invocation: RecordingActionInvocation | None = None,
) -> tuple[Orchestrator, MemoryTurnSink]:
    turns = MemoryTurnSink()
    forms = forms or FormRegistry()
    invocation = invocation or RecordingActionInvocation()
    text_path = TextPath(
        intent_llm=intent_llm or _FakeIntentLLM(intent),
        moderation_llm=moderation_llm or _FakeModerationLLM(violated=violated),
        prompts=FakePromptProvider(),
        policies=list(policies),
        scheme_catalog=scheme_catalog or FakeSchemeCatalog(),
        nearest_max_km=50.0,
        components=Components(
            redact=redact,
            discover=_FakeDiscovery(discovery),
            plan=plan,
            compose=compose,
            localize=localize or FakeLocalizer(),
        ),
        turns=turns,
        telemetry=_Telemetry(),
        area_lookup=area_lookup or FakeAreaLookup({"pune": [_PUNE_MATCH]}),
        clarification_text=load_clarification_text(),
        edge_translation=edge_translation or EdgeTranslation(routes={}),
        forms=forms,
        settle_asks=settle_asks,
        file_text_forms=TextFormFiler(
            DetailsFiler(
                forms=forms,
                invocation_for=lambda _: invocation,
                clarification_text=load_clarification_text(),
            )
        ),
    )
    orch = Orchestrator(
        paths={TextQuery: text_path},
        session_busy_answer=answer_for_session_busy(load_clarification_text()),
        sessions=sessions or NoSessionStore(),
    )
    return orch, turns


async def _collect(orch: Orchestrator, turn: UserTurn | None = None):
    events = [event async for event in orch.run(turn or _turn(), _ctx())]
    assert_well_formed(events)
    return events


async def test_a_text_turn_runs_on_its_path() -> None:
    path = _FakePath()
    orch = Orchestrator(
        paths={TextQuery: path},
        session_busy_answer=answer_for_session_busy(load_clarification_text()),
        sessions=NoSessionStore(),
    )

    events = [event async for event in orch.run(_turn(), _ctx())]

    assert isinstance(events[0], TurnStarted)
    assert isinstance(events[1], TurnFinished)
    assert path.turns == [_turn()]


async def test_a_served_ask_is_answered_end_to_end() -> None:
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("Wheat is 2,275 Rs [1].")
    orch, turns = _build(
        intent=_one_ask(), discovery=_served_discovery(), plan=plan, compose=compose
    )

    events = await _collect(orch)

    # the stream: started, one claim, finished — in that order
    assert isinstance(events[0], TurnStarted)
    assert isinstance(events[-1], TurnFinished)
    claims = [e for e in events if isinstance(e, Claim)]
    assert len(claims) == 1
    assert isinstance(claims[0].content, TextBlock)
    assert claims[0].content.text == "Wheat is 2,275 Rs [1]."

    finished = events[-1]
    assert finished.outcome.status is TurnStatus.ANSWERED
    assert finished.sources[0].name == "Agmarknet"
    # the planner ran past the barrier, with the verdict already cleared
    assert plan.calls == 1 and plan.verdict_was_set is True
    assert compose.calls == 1
    # the turn was recorded closed
    assert turns.records["t1"].finished == finished


async def test_moderation_reject_refuses_before_the_planner() -> None:
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("unused")
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=plan,
        compose=compose,
        violated="delete-command",
        policies=(DELETE_COMMAND,),
    )

    events = await _collect(orch)

    finished = events[-1]
    assert finished.outcome.status is TurnStatus.REJECTED
    assert any(isinstance(b, RefusalBlock) for b in finished.content)
    # nothing side-effecting ran past the barrier
    assert plan.calls == 0 and compose.calls == 0


async def test_nobody_serving_is_no_match_without_planning() -> None:
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("unused")
    empty = a_discovery()
    orch, _ = _build(intent=_one_ask(), discovery=empty, plan=plan, compose=compose)

    events = await _collect(orch)

    assert events[-1].outcome.status is TurnStatus.NO_MATCH
    # no candidate → the planner and composer are never spent
    assert plan.calls == 0 and compose.calls == 0


async def test_nobody_serving_names_the_place() -> None:
    """Understood, but nobody serves it here. Not the out-of-scope reply."""

    empty = a_discovery()
    orch, _ = _build(
        intent=_one_ask(),
        discovery=empty,
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("unused"),
    )

    events = await _collect(orch, _turn(location=Location(area="Pune")))

    assert [block.text for block in events[-1].content] == [
        "I could not find a source that answers this for Pune yet."
    ]


async def test_an_ask_whose_every_provider_the_client_ruled_out_is_no_match() -> None:
    """The accepted cost of an exclusive ranking (ADR-0019).

    A provider was there and the client's ranking excluded it, so the ask has
    nowhere left to go. The farmer is told we could not find enough
    information — the same reply as "nobody serves this" — and never an
    error, because nothing failed. The planner is not spent on it either.
    """

    ranked_out = a_discovery(
        discovered(priority=a_priority("state-mandi", kept=(), dropped=("agmarknet",)))
    )
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("unused")
    orch, _ = _build(
        intent=_one_ask(), discovery=ranked_out, plan=plan, compose=compose
    )

    events = await _collect(orch)

    assert events[-1].outcome.status is TurnStatus.NO_MATCH
    assert events[-1].outcome.cause is None  # not a failure — a ruled-out ask
    assert plan.calls == 0 and compose.calls == 0


async def test_no_asks_is_no_match_with_a_message() -> None:
    """The classifier found nothing to ask about. Say so, rather than build
    the no-provider reply from zero asks, which is an empty bubble."""

    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("unused")
    empty = a_discovery()
    orch, _ = _build(
        intent=IntentClassification(asks=(), confidence=0.1),
        discovery=empty,
        plan=plan,
        compose=compose,
    )

    events = await _collect(orch)

    finished = events[-1]
    assert finished.outcome.status is TurnStatus.NO_MATCH
    assert [block.text for block in finished.content] == [NO_MATCH_TEXT]
    assert plan.calls == 0 and compose.calls == 0


async def test_an_unlocated_advisory_ask_is_answered() -> None:
    """ "How do I grow potatoes" names nowhere. Settled, it goes on to the
    planner and composer. Whether it needs a place is settlement's rule."""

    advisory = build_capability(
        provider_id="kvk",
        provider_name="KVK",
        capability="openagrinet:KnowledgeAdvisory",
        resource_id="res:kvk:potato",
        observed_categories=("Crop",),
    )
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("Sow in October [1].")
    orch, _ = _build(
        intent=IntentClassification(
            asks=(
                ClassifiedAsk(
                    agriculture_subjects="potato",
                    subject_categories=SubjectCategory.CROP,
                    interaction_type=InteractionType.ADVISE,
                ),
            ),
            confidence=0.9,
        ),
        discovery=a_discovery(discovered(capabilities=(advisory,))),
        plan=plan,
        compose=compose,
    )

    events = await _collect(orch, _turn("how do I grow potatoes", location=None))

    assert events[-1].outcome.status is TurnStatus.ANSWERED
    assert plan.calls == 1 and compose.calls == 1


async def test_an_ask_awaiting_a_form_ends_the_turn_on_the_form() -> None:
    """The composer's referral comes first, the form last, and the turn waits
    for the farmer: requires_input, no cause."""

    plan = _FakePlan(_evidence(results=(), awaiting={0: _GRIEVANCE_FORM}))
    compose = _FakeCompose("Please fill in the form below.")
    orch, _ = _build(
        intent=_one_ask(), discovery=_served_discovery(), plan=plan, compose=compose
    )

    events = await _collect(orch)

    finished = events[-1]
    assert finished.outcome.status is TurnStatus.REQUIRES_INPUT
    assert finished.outcome.cause is None
    text, form = finished.content
    assert isinstance(text, TextBlock) and text.text == "Please fill in the form below."
    assert isinstance(form, FormBlock) and form.form == _GRIEVANCE_FORM


async def test_some_asks_unserved_is_partial() -> None:
    plan = _FakePlan(
        _evidence(
            results=(Result(ask_id=0, source=AGMARKNET, data={"modal": 2275}),),
            ask_count=2,
        )
    )
    compose = _FakeCompose("Wheat is 2,275 Rs [1]. I could not find the cotton price.")
    orch, _ = _build(
        intent=_one_ask(2), discovery=_served_discovery(), plan=plan, compose=compose
    )

    events = await _collect(orch)

    assert events[-1].outcome.status is TurnStatus.PARTIALLY_ANSWERED


async def test_all_calls_failing_is_unavailable() -> None:
    plan = _FakePlan(
        _evidence(
            results=(),
            failures=(
                Failure(
                    ask_id=0,
                    capability="openagrinet:MandiPrice",
                    reason="502",
                    retryable=True,
                ),
            ),
        )
    )
    compose = _FakeCompose("The price service could not be reached just now.")
    orch, _ = _build(
        intent=_one_ask(), discovery=_served_discovery(), plan=plan, compose=compose
    )

    events = await _collect(orch)

    finished = events[-1]
    assert finished.outcome.status is TurnStatus.UNAVAILABLE
    assert (
        finished.outcome.cause is not None
        and finished.outcome.cause.value == "provider_unavailable"
    )


async def test_nothing_found_is_not_an_outage() -> None:
    """The provider was reached and had nothing. No service was down, so the
    farmer must not be told to retry one."""

    plan = _FakePlan(_evidence(results=()))
    compose = _FakeCompose("No weather for Pune today.")
    orch, _ = _build(
        intent=_one_ask(), discovery=_served_discovery(), plan=plan, compose=compose
    )

    events = await _collect(orch)

    assert events[-1].outcome.status is TurnStatus.NO_MATCH


async def test_a_streamed_claim_carries_the_sources_it_cites() -> None:
    """A claim is streamed before the terminal frame, so a caller has nothing
    to join a bare `sourceId` to until the turn ends."""

    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("Wheat is 2,275 Rs [1]."),
    )

    events = await _collect(orch)

    claims = [event for event in events if isinstance(event, Claim)]
    assert [source.name for source in claims[0].sources] == ["Agmarknet"]


async def test_the_one_source_cited_reaches_the_farmer_as_one() -> None:

    practices = Source(
        id="1", name="Package of Practices", kind=SourceKind.PROVIDER, url=None
    )
    mango_guide = Source(
        id="2", name="KAU Mango Guide", kind=SourceKind.PROVIDER, url=None
    )
    evidence = build_evidence(
        results=(
            Result(ask_id=0, source=practices, data={"v": 1}),
            Result(ask_id=0, source=mango_guide, data={"v": 2}),
        ),
    )
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(evidence),
        compose=_FakeCompose("", chunks=("Plant grafts in June. [", "2]")),
    )

    events = await _collect(orch)

    streamed = "".join(e.text for e in events if isinstance(e, ClaimDelta))
    claim = next(e for e in events if isinstance(e, Claim))
    assert streamed == claim.content.text == "Plant grafts in June. [1]"
    assert [(s.id, s.name) for s in claim.sources] == [("1", "KAU Mango Guide")]
    assert claim.content.source_ids == ("1",)


async def test_an_input_type_without_a_path_names_itself() -> None:
    orch = Orchestrator(
        paths={},
        session_busy_answer=answer_for_session_busy(load_clarification_text()),
        sessions=NoSessionStore(),
    )

    with pytest.raises(NoPathForInputTypeError, match="TextQuery"):
        await _collect(orch)


def test_unrouted_input_types_lists_the_input_type_without_a_path() -> None:
    class _OtpReply(TurnInput):
        code: str

    input_types = [TextQuery, _OtpReply]

    assert unrouted_input_types({TextQuery: _FakePath()}, input_types) == [_OtpReply]


_GRIEVANCE = FormContext(scheme="PM-KISAN", category="Grievance", action="support")


def _form_turn() -> UserTurn:
    return UserTurn(
        input=FormSubmission(
            form_id="f1", context=_GRIEVANCE, submission_id="sub1", values=()
        ),
        session_id="s1",
        transaction_id="t1",
        source_lang=LanguageTag("en"),
        target_lang=LanguageTag("en"),
        channel="web",
    )


def _form_ctx(sender_id: str = "c1", session_id: str = "s1") -> TurnContext:
    return TurnContext(
        trace_id="t1", message_id="m1", session_id=session_id, sender_id=sender_id
    )


def _state_with(form_id: str) -> SessionState:
    return SessionState(forms={form_id: FormDone(submission=_form_turn().input)})


def _forms_with(form_id: str) -> FormRecords:
    return _state_with(form_id).forms


class _SessionFormPath:
    def __init__(
        self, *, saves: FormRecords | None = None, hold: anyio.Event | None = None
    ) -> None:
        self.saves = saves
        self.hold = hold
        self.started = anyio.Event()
        self.seen_states: list[SessionState] = []
        self.seen_kept: list[bool] = []
        self.running_count = 0
        self.most_running_at_once = 0

    async def run(self, turn, *, ctx, recorder, session):
        self.seen_states.append(session.state)
        self.seen_kept.append(session.is_kept)
        self.running_count += 1
        self.most_running_at_once = max(self.most_running_at_once, self.running_count)
        self.started.set()
        try:
            if self.saves is not None:
                session.update_forms(self.saves)
            yield ClaimDelta(text="filing")
            if self.hold is not None:
                await self.hold.wait()
            yield TurnFinished(
                outcome=TurnOutcome(status=TurnStatus.ANSWERED, confidence=80)
            )
        finally:
            self.running_count -= 1


def _session_orchestrator(
    path: _SessionFormPath,
    store: FakeKeyValueStore | None,
    *,
    text_path: _FakePath | None = None,
    acquire_timeout_seconds: float = 30,
    write_deadline_seconds: float = 3,
) -> Orchestrator:
    sessions: Sessions = (
        NoSessionStore()
        if store is None
        else SessionStore(
            store,
            acquire_timeout_seconds=acquire_timeout_seconds,
            write_deadline_seconds=write_deadline_seconds,
        )
    )
    return Orchestrator(
        paths={TextQuery: text_path or _FakePath(), FormSubmission: path},
        session_busy_answer=answer_for_session_busy(load_clarification_text()),
        sessions=sessions,
    )


async def _run_form(
    orch: Orchestrator, *, ctx: TurnContext | None = None
) -> list[TurnEvent]:
    return [event async for event in orch.run(_form_turn(), ctx or _form_ctx())]


def _saved_state(store: FakeKeyValueStore, key: str = "c1:s1") -> SessionState:
    return SessionState.model_validate_json(store.values[key])


async def test_a_form_turn_loads_its_session_and_saves_the_change() -> None:
    store = FakeKeyValueStore()
    store.values["c1:s1"] = _state_with("old").model_dump_json()
    path = _SessionFormPath(saves=_forms_with("new"))

    await _run_form(_session_orchestrator(path, store))

    assert path.seen_states == [_state_with("old")]
    assert path.seen_kept == [True]
    assert _saved_state(store) == _state_with("new")


async def test_an_unchanged_session_is_not_saved() -> None:
    store = FakeKeyValueStore()

    await _run_form(_session_orchestrator(_SessionFormPath(), store))

    assert store.set_calls == []


async def test_a_stream_closed_from_another_task_saves_and_unlocks() -> None:
    store = FakeKeyValueStore()
    path = _SessionFormPath(saves=_forms_with("new"), hold=anyio.Event())
    events = _session_orchestrator(path, store).run(_form_turn(), _form_ctx())

    async for event in events:
        if isinstance(event, ClaimDelta):
            break
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(events.aclose)  # type: ignore[attr-defined]

    assert _saved_state(store) == _state_with("new")
    assert not store.is_locked("c1:s1")


async def test_a_cancelled_consumer_still_saves_and_unlocks() -> None:
    store = FakeKeyValueStore()
    path = _SessionFormPath(saves=_forms_with("new"), hold=anyio.Event())
    orch = _session_orchestrator(path, store)
    filing_seen = anyio.Event()

    # As the transport does on a client disconnect: the stream is closed
    # inside the consumer's cancelled task.
    async def consume() -> None:
        stream = orch.run(_form_turn(), _form_ctx())
        assert isinstance(stream, AsyncGenerator)
        async with aclosing(stream) as events:
            async for event in events:
                if isinstance(event, ClaimDelta):
                    filing_seen.set()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(consume)
        await filing_seen.wait()
        tasks.cancel_scope.cancel()

    assert _saved_state(store) == _state_with("new")
    assert not store.is_locked("c1:s1")


async def test_a_failed_save_keeps_the_answer_already_given() -> None:
    path = _SessionFormPath(saves=_forms_with("new"))

    events = await _run_form(_session_orchestrator(path, FailingSaveStore()))

    assert events[-1].outcome.status is TurnStatus.ANSWERED  # type: ignore[union-attr]


async def test_a_failed_release_keeps_the_answer_already_given() -> None:
    events = await _run_form(
        _session_orchestrator(_SessionFormPath(), FailingReleaseStore())
    )

    assert events[-1].outcome.status is TurnStatus.ANSWERED  # type: ignore[union-attr]


@pytest.mark.parametrize("store_kind", [HangingSaveStore, HangingReleaseStore])
async def test_a_hung_store_gives_up_after_the_deadline(
    store_kind: type[HangingStore],
) -> None:
    store = store_kind()
    orch = _session_orchestrator(
        _SessionFormPath(saves=_forms_with("new")),
        store,
        write_deadline_seconds=0.05,
    )
    events: list[TurnEvent] = []
    finished = anyio.Event()
    finished_before_let_go = False

    async def run_turn() -> None:
        events.extend(await _run_form(orch))
        finished.set()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(run_turn)
        with anyio.move_on_after(1):
            await finished.wait()
        finished_before_let_go = finished.is_set()
        store.let_go.set()

    assert finished_before_let_go
    assert events[-1].outcome.status is TurnStatus.ANSWERED  # type: ignore[union-attr]


async def test_two_form_turns_in_one_session_run_one_after_the_other() -> None:
    store = FakeKeyValueStore()
    path = _SessionFormPath(saves=_forms_with("new"), hold=anyio.Event())
    orch = _session_orchestrator(path, store)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(_run_form, orch)
        tasks.start_soon(_run_form, orch)
        await path.started.wait()
        await anyio.sleep(0.05)
        assert path.seen_states == [SessionState()]
        assert path.hold is not None
        path.hold.set()

    assert path.most_running_at_once == 1
    assert path.seen_states == [SessionState(), _state_with("new")]


async def test_a_form_turn_past_the_lock_wait_gets_the_busy_answer() -> None:
    store = FakeKeyValueStore()
    path = _SessionFormPath()
    orch = _session_orchestrator(path, store, acquire_timeout_seconds=0.05)

    async with store.lock("c1:s1", lease_seconds=1, acquire_timeout_seconds=1):
        events = await _run_form(orch)

    finished = events[-1]
    assert isinstance(finished, TurnFinished)
    assert finished.outcome.status is TurnStatus.UNAVAILABLE
    assert finished.outcome.cause is Cause.TIMEOUT
    assert finished.content == (TextBlock(text=load_clarification_text().session_busy),)
    assert path.seen_states == []
    assert store.set_calls == []


async def test_two_senders_with_one_session_id_keep_two_states() -> None:
    store = FakeKeyValueStore()

    await _run_form(
        _session_orchestrator(_SessionFormPath(saves=_forms_with("c1")), store),
        ctx=_form_ctx(sender_id="c1"),
    )
    second = _SessionFormPath(saves=_forms_with("c2"))
    await _run_form(_session_orchestrator(second, store), ctx=_form_ctx(sender_id="c2"))

    assert second.seen_states == [SessionState()]
    assert set(store.values) == {"c1:s1", "c2:s1"}


async def test_a_text_turn_runs_inside_the_session_and_saves_nothing() -> None:
    store = FakeKeyValueStore()
    orch = _session_orchestrator(_SessionFormPath(), store)

    await _collect(orch)

    assert store.locked_keys == ["c1:s1"]
    assert store.set_calls == []
    assert not store.is_locked("c1:s1")


async def test_a_text_turn_waits_behind_a_form_turn_in_the_same_session() -> None:
    store = FakeKeyValueStore()
    form_path = _SessionFormPath(hold=anyio.Event())
    text_path = _FakePath()
    orch = _session_orchestrator(form_path, store, text_path=text_path)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(_run_form, orch)
        await form_path.started.wait()
        tasks.start_soon(_collect, orch)
        await anyio.sleep(0.05)
        assert text_path.turns == []
        assert form_path.hold is not None
        form_path.hold.set()

    assert len(text_path.turns) == 1


async def test_a_text_turn_past_the_lock_wait_answers_busy_without_running() -> None:
    store = FakeKeyValueStore()
    text_path = _FakePath()
    orch = _session_orchestrator(
        _SessionFormPath(), store, text_path=text_path, acquire_timeout_seconds=0.05
    )

    async with store.lock("c1:s1", lease_seconds=1, acquire_timeout_seconds=1):
        events = await _collect(orch)

    finished = events[-1]
    assert isinstance(finished, TurnFinished)
    assert finished.outcome.status is TurnStatus.UNAVAILABLE
    assert finished.outcome.cause is Cause.TIMEOUT
    assert text_path.turns == []


async def test_a_form_turn_without_a_store_runs_on_an_empty_session() -> None:
    path = _SessionFormPath(saves=_forms_with("new"))

    events = await _run_form(_session_orchestrator(path, store=None))

    assert isinstance(events[-1], TurnFinished)
    assert path.seen_states == [SessionState()]
    assert path.seen_kept == [False]


async def test_an_unreachable_store_runs_the_turn_on_a_one_turn_session() -> None:
    path = _SessionFormPath(saves=_forms_with("new"))

    events = await _run_form(_session_orchestrator(path, UnreachableStore()))

    assert events[-1].outcome.status is TurnStatus.ANSWERED  # type: ignore[union-attr]
    assert path.seen_states == [SessionState()]
    assert path.seen_kept == [False]


async def test_a_store_that_cannot_be_read_gives_an_empty_session() -> None:
    path = _SessionFormPath()

    await _run_form(_session_orchestrator(path, FailingReadStore()))

    assert path.seen_states == [SessionState()]
    assert path.seen_kept == [False]


async def test_a_session_that_could_not_be_read_is_never_saved_over() -> None:
    store = FailingReadStore()
    store.values["c1:s1"] = _state_with("stored").model_dump_json()
    path = _SessionFormPath(saves=_forms_with("new"))

    await _run_form(_session_orchestrator(path, store))

    assert store.set_calls == []
    assert _saved_state(store) == _state_with("stored")
    assert not store.is_locked("c1:s1")


async def test_a_turn_cancelled_while_its_session_is_read_releases_the_lock() -> None:
    store = HangingReadStore()
    orch = _session_orchestrator(_SessionFormPath(saves=_forms_with("new")), store)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(_run_form, orch)
        await store.reading.wait()
        tasks.cancel_scope.cancel()

    assert not store.is_locked("c1:s1")
    assert store.set_calls == []


_NEEDS_PLACE = NeedsClarification(open_slots=(Slot(AskSlot.PLACE, Missing()),))
_SETTLED = Settled(Frame(slots=()))


async def test_an_unsettled_ask_is_asked_by_the_composer() -> None:
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("Which district?")
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=plan,
        compose=compose,
        settle_asks=settles_with(_NEEDS_PLACE),
    )

    events = await _collect(orch)

    assert plan.calls == 0
    [entry] = compose.evidence.ask_evidences
    assert entry.outcome == _NEEDS_PLACE
    assert events[-1].outcome.status is TurnStatus.REQUIRES_INPUT


async def test_a_settled_ask_is_served_beside_a_question() -> None:
    """The settled ask is planned on its own; the composer gets both asks,
    in the farmer's order."""

    wheat_evidence = build_evidence(
        asks=(an_ask(id=1),),
        results=(Result(ask_id=1, source=AGMARKNET, data={"modal": 2275}),),
    )
    plan = _FakePlan(wheat_evidence)
    compose = _FakeCompose("Wheat is 2,275 Rs [1]. Which district for the rain?")
    orch, _ = _build(
        intent=_one_ask(2),
        discovery=a_discovery(discovered(1, capabilities=(CAPABILITY,))),
        plan=plan,
        compose=compose,
        settle_asks=settles_with(_NEEDS_PLACE, _SETTLED),
    )

    events = await _collect(orch)

    assert [found.ask.id for found in plan.discovery.asks] == [1]
    question, answer = compose.evidence.ask_evidences
    assert question.outcome == _NEEDS_PLACE
    assert answer == wheat_evidence.ask_evidences[0]
    assert events[-1].outcome.status is TurnStatus.REQUIRES_INPUT


async def test_nobody_serving_beside_a_question_reaches_the_composer() -> None:
    """The fixed "nobody serves" reply would drop the question, so the
    composer writes both."""

    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("No onion prices found. Which district for the rain?")
    nobody = a_discovery()
    orch, _ = _build(
        intent=_one_ask(2),
        discovery=nobody,
        plan=plan,
        compose=compose,
        settle_asks=settles_with(_SETTLED, _NEEDS_PLACE),
    )

    events = await _collect(orch)

    assert plan.calls == 0
    unanswered, question = compose.evidence.ask_evidences
    assert unanswered.outcome.is_unanswered is True
    assert question.outcome == _NEEDS_PLACE
    assert events[-1].outcome.status is TurnStatus.REQUIRES_INPUT


async def test_an_ask_we_cannot_serve_ends_the_turn() -> None:
    """The composer says why. No question is asked, so the turn does not
    wait on the farmer."""

    cannot_serve = CannotServe(
        slot=Slot(
            AskSlot.SCHEME,
            Unservable("PM Kisan Samman Nidhi", UnservableReason.NO_FORM),
        )
    )
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("We cannot take a PM Kisan complaint here.")
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=plan,
        compose=compose,
        settle_asks=settles_with(cannot_serve),
    )

    events = await _collect(orch)

    assert plan.calls == 0
    [entry] = compose.evidence.ask_evidences
    assert entry.outcome == cannot_serve
    assert events[-1].outcome.status is TurnStatus.NO_MATCH


async def test_the_pick_list_follows_the_question() -> None:
    """The composer asks which one. Code lists the choices after it."""

    other_pune = _PUNE_MATCH.model_copy(update={"within": ("India", "Telangana")})
    which_pune = NeedsClarification(
        open_slots=(Slot(AskSlot.PLACE, Ambiguous("Pune", (_PUNE_MATCH, other_pune))),)
    )
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("Which Pune do you mean?"),
        settle_asks=settles_with(which_pune),
    )

    events = await _collect(orch)

    question, choices = events[-1].content
    assert isinstance(question, TextBlock)
    assert question.text == "Which Pune do you mean?"
    assert isinstance(choices, TextBlock)
    assert choices.text == "1. Pune, Maharashtra\n2. Pune, Telangana"


_KISAN_FIELDS = build_field_slots(
    find_action_schema(PMKISAN_SUPPORT), provider=build_capability(provider_id="desk")
)


def _asks_kisan_fields(asks, **_):
    """Settles the one ask on PM-KISAN's form, asking its first group."""

    group = tuple(
        slot
        for slot in _KISAN_FIELDS
        if slot.name in {"grievance.category.code", "grievance.description"}
    )
    (ask,) = asks
    return (AskSettlement(ask, NeedsClarification(group), Frame(_KISAN_FIELDS)),)


async def test_a_text_turn_keeps_its_asks_in_the_session() -> None:
    store = FakeKeyValueStore()
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("What went wrong, and what happened?"),
        settle_asks=_asks_kisan_fields,
        sessions=SessionStore(store),
    )

    await _collect(orch)

    (kept,) = _saved_state(store).asks
    assert kept.status is AskStatus.OPEN
    fields = {field.name: field for field in kept.fields}
    assert fields["grievance.description"].input_state is InputState.ASKED
    assert fields["enrolmentId"].input_state is InputState.PENDING
    assert fields["provider.id"].value == "desk"


async def test_a_session_lives_one_hour() -> None:
    """Long enough for a farmer to find an enrolment ID and come back."""

    store = FakeKeyValueStore()
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("What went wrong, and what happened?"),
        settle_asks=_asks_kisan_fields,
        sessions=SessionStore(store),
    )

    await _collect(orch)

    assert store.ttl_seconds_by_key["c1:s1"] == 3600


async def test_a_turn_picks_up_the_sessions_open_asks() -> None:
    """Intent says the message continues the open complaint: it is asked
    again."""

    store = FakeKeyValueStore()
    complaint = an_ask(id=0, subject_categories=SubjectCategory.GRIEVANCE)
    store.values["c1:s1"] = SessionState(
        asks=(StoredAsk(ask=complaint, status=AskStatus.OPEN),)
    ).model_dump_json()
    settled: list[tuple] = []

    def settle(asks, **context):
        settled.append(tuple(asks))
        return _asks_kisan_fields(asks)

    orch, _ = _build(
        intent=IntentClassification(
            open_ask_updates=(OpenAskUpdate(ask_id=0, status=OpenAskStatus.CONTINUES),)
        ),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("What went wrong, and what happened?"),
        settle_asks=settle,
        sessions=SessionStore(store),
    )

    await _collect(orch)

    assert [ask.subject_category for ask in settled[0]] == ["Grievance"]


async def test_an_open_journey_waits_in_the_session_through_another_question() -> None:
    store = FakeKeyValueStore()
    complaint = StoredAsk(
        ask=an_ask(id=0, subject_categories=SubjectCategory.GRIEVANCE),
        status=AskStatus.OPEN,
    )
    store.values["c1:s1"] = SessionState(asks=(complaint,)).model_dump_json()
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("Wheat is 2,275 Rs [1]."),
        sessions=SessionStore(store),
    )

    await _collect(orch)

    kept = _saved_state(store).asks
    assert complaint in kept
    assert [ask.ask.subject_category for ask in kept] == ["Market", "Grievance"]


async def test_a_dropped_journey_is_kept_closed_in_the_session() -> None:
    store = FakeKeyValueStore()
    complaint = StoredAsk(
        ask=an_ask(id=0, subject_categories=SubjectCategory.GRIEVANCE),
        status=AskStatus.OPEN,
    )
    store.values["c1:s1"] = SessionState(asks=(complaint,)).model_dump_json()
    orch, _ = _build(
        intent=IntentClassification(
            open_ask_updates=(OpenAskUpdate(ask_id=0, status=OpenAskStatus.DROPPED),)
        ),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("unused"),
        sessions=SessionStore(store),
    )

    await _collect(orch)

    (kept,) = _saved_state(store).asks
    assert kept.status is AskStatus.DROPPED


async def test_an_ask_closed_on_an_earlier_turn_stays_in_the_session() -> None:
    store = FakeKeyValueStore()
    closed = StoredAsk(
        ask=an_ask(id=0, subject_categories=SubjectCategory.GRIEVANCE),
        status=AskStatus.DROPPED,
    )
    store.values["c1:s1"] = SessionState(asks=(closed,)).model_dump_json()
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("Wheat is 2,275 Rs [1]."),
        sessions=SessionStore(store),
    )

    await _collect(orch)

    assert closed in _saved_state(store).asks


async def test_a_refused_turn_keeps_no_asks() -> None:
    store = FakeKeyValueStore()
    orch, _ = _build(
        intent=_one_ask(),
        discovery=_served_discovery(),
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("unused"),
        violated="delete-command",
        policies=(DELETE_COMMAND,),
        settle_asks=_asks_kisan_fields,
        sessions=SessionStore(store),
    )

    await _collect(orch)

    assert store.set_calls == []


_PMFBY_SUPPORT = FormContext(scheme="PMFBY", category="Grievance", action="support")
_PMFBY_DESK = build_capability(
    provider_id="pmfby-desk",
    provider_name="PMFBY desk",
    capability="openagrinet:Grievance",
    resource_id="res:pmfby:grievance",
    observed_categories=("Grievance",),
)
_PMFBY_COMPLAINT = an_ask(
    subject_categories=SubjectCategory.GRIEVANCE,
    interaction_type=InteractionType.ACT,
    scheme=Scheme(code="PMFBY", name="Pradhan Mantri Fasal Bima Yojana"),
    action=ProviderAction.SUPPORT,
)
_PMFBY_VALUES = {
    "enrolmentId": "PMF1234567",
    "applicantMobile": "9876543210",
    "cropYear": "2025",
    "season": "Kharif",
    "grievance.description": "Claim not paid",
}


def _settles_pmfby_fields(asks, **_):
    """Every field of PMFBY's form given: the complaint is settled."""

    slots = build_field_slots(
        find_action_schema(_PMFBY_SUPPORT), provider=_PMFBY_DESK, values=_PMFBY_VALUES
    )
    return tuple(
        AskSettlement(ask, Settled(Frame(slots)), Frame(slots)) for ask in asks
    )


def _text_only(turn: UserTurn) -> UserTurn:
    return turn.model_copy(update={"accepts_forms": False})


def _build_pmfby_journey(**overrides):
    return _build(
        intent=IntentClassification(
            asks=(
                ClassifiedAsk(
                    subject_categories=SubjectCategory.GRIEVANCE,
                    interaction_type=InteractionType.ACT,
                    scheme=_PMFBY_COMPLAINT.scheme,
                    action=ProviderAction.SUPPORT,
                ),
            )
        ),
        discovery=a_discovery(
            discovered(_PMFBY_COMPLAINT, capabilities=(_PMFBY_DESK,))
        ),
        forms=build_grievance_forms(),
        settle_asks=_settles_pmfby_fields,
        **overrides,
    )


async def test_a_text_only_clients_settled_form_is_filed() -> None:
    """Every field was asked in text: the details go to the provider, and the
    composer words its answer. No form block."""

    invocation = RecordingActionInvocation({"ticket": "PMFBY-77"})
    compose = _FakeCompose("Your complaint is filed, ticket PMFBY-77 [1].")
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    orch, _ = _build_pmfby_journey(plan=plan, compose=compose, invocation=invocation)

    events = await _collect(orch, _text_only(_turn("Claim not paid")))

    (call,) = invocation.calls
    assert call.action is ProviderAction.SUPPORT
    assert call.attributes["grievance"]["description"] == "Claim not paid"
    assert plan.calls == 0
    (entry,) = compose.evidence.ask_evidences
    assert entry.is_served
    assert not any(isinstance(block, FormBlock) for block in events[-1].content)


async def test_a_form_filed_in_text_is_done_in_the_session() -> None:
    store = FakeKeyValueStore()
    orch, _ = _build_pmfby_journey(
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        compose=_FakeCompose("Filed [1]."),
        invocation=RecordingActionInvocation({"ticket": "PMFBY-77"}),
        sessions=SessionStore(store),
    )

    await _collect(orch, _text_only(_turn("Claim not paid")))

    state = _saved_state(store)
    (done,) = state.forms.values()
    assert isinstance(done, FormDone)
    (kept,) = state.asks
    assert kept.status is AskStatus.SETTLED


async def test_a_client_that_shows_forms_is_still_offered_the_form() -> None:
    invocation = RecordingActionInvocation()
    plan = _FakePlan(_ANSWERED_EVIDENCE)
    orch, _ = _build_pmfby_journey(
        plan=plan, compose=_FakeCompose("Here is the form."), invocation=invocation
    )

    await _collect(orch, _turn("Claim not paid"))

    assert invocation.calls == []
    assert list(plan.awaiting) == [0]


async def test_a_refused_filing_ends_the_turn_with_the_form_paths_answer() -> None:
    invocation = RecordingActionInvocation(
        failure=ProviderActionFailedError(
            ProviderAction.SUPPORT,
            "openagrinet:Grievance",
            503,
            FailureClass.TRANSIENT,
        )
    )
    compose = _FakeCompose("unused")
    orch, _ = _build_pmfby_journey(
        plan=_FakePlan(_ANSWERED_EVIDENCE), compose=compose, invocation=invocation
    )

    events = await _collect(orch, _text_only(_turn("Claim not paid")))

    assert compose.calls == 0
    assert events[-1].outcome.status is not TurnStatus.ANSWERED


async def test_the_planner_answers_the_other_asks_beside_a_filed_form() -> None:
    """ "Wheat price, and my claim was not paid": the price is the planner's,
    the complaint was filed in code."""

    complaint = _PMFBY_COMPLAINT.model_copy(update={"id": 1})

    def settle(asks, **_):
        price, filed = asks
        return (
            AskSettlement(price, Settled(Frame(slots=()))),
            *_settles_pmfby_fields((filed,)),
        )

    plan = _FakePlan(_ANSWERED_EVIDENCE)
    compose = _FakeCompose("Wheat is 2,275 Rs [1]. Filed [2].")
    orch, _ = _build(
        intent=IntentClassification(
            asks=(
                *_one_ask().asks,
                ClassifiedAsk(
                    subject_categories=SubjectCategory.GRIEVANCE,
                    interaction_type=InteractionType.ACT,
                    scheme=complaint.scheme,
                    action=ProviderAction.SUPPORT,
                ),
            )
        ),
        discovery=a_discovery(
            discovered(capabilities=(CAPABILITY,)),
            discovered(complaint, capabilities=(_PMFBY_DESK,)),
        ),
        forms=build_grievance_forms(),
        settle_asks=settle,
        plan=plan,
        compose=compose,
        invocation=RecordingActionInvocation({"ticket": "PMFBY-77"}),
    )

    await _collect(orch, _text_only(_turn("Wheat price, and my claim")))

    assert [discovered.ask.id for discovered in plan.discovery.asks] == [0]
    assert [source.id for source in compose.evidence.sources] == ["1", "2"]
    assert all(entry.is_served for entry in compose.evidence.ask_evidences)


_PMKISAN_DESK = build_capability(
    provider_id="kisan-desk",
    provider_name="PM-KISAN desk",
    capability="openagrinet:Grievance",
    resource_id="res:pmkisan:grievance",
    observed_categories=("Grievance",),
)
_PMKISAN_VALUES = {
    "enrolmentId": "PMK1234567",
    "grievance.category.code": "G001",
    "grievance.description": "Money not received",
}
_CHALLENGE = {"challenge": {"issued": {"method": "OTP", "channel": "SMS"}}}


def _settles_pmkisan_fields(asks, **_):
    slots = build_field_slots(
        find_action_schema(PMKISAN_SUPPORT),
        provider=_PMKISAN_DESK,
        values=_PMKISAN_VALUES,
    )
    return tuple(
        AskSettlement(ask, Settled(Frame(slots)), Frame(slots)) for ask in asks
    )


def _build_pmkisan_journey(**overrides):
    complaint = an_ask(
        subject_categories=SubjectCategory.GRIEVANCE,
        interaction_type=InteractionType.ACT,
        scheme=Scheme(code="PM-KISAN", name="PM-KISAN"),
        action=ProviderAction.SUPPORT,
    )
    return _build(
        intent=IntentClassification(
            asks=(
                ClassifiedAsk(
                    subject_categories=SubjectCategory.GRIEVANCE,
                    interaction_type=InteractionType.ACT,
                    scheme=complaint.scheme,
                    action=ProviderAction.SUPPORT,
                ),
            )
        ),
        discovery=a_discovery(discovered(complaint, capabilities=(_PMKISAN_DESK,))),
        forms=build_grievance_forms(),
        settle_asks=_settles_pmkisan_fields,
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        **overrides,
    )


async def test_a_form_that_needs_init_asks_for_the_otp_in_text() -> None:
    """PM-KISAN sends an OTP first. The farmer is asked for it as a question,
    not shown the OTP form."""

    invocation = RecordingActionInvocation(replies={ProviderAction.INIT: _CHALLENGE})
    compose = _FakeCompose("Please send the OTP you just got.")
    orch, _ = _build_pmkisan_journey(
        compose=compose,
        invocation=invocation,
        sessions=SessionStore(FakeKeyValueStore()),
    )

    events = await _collect(orch, _text_only(_turn("Money not received")))

    assert [call.action for call in invocation.calls] == [ProviderAction.INIT]
    (entry,) = compose.evidence.ask_evidences
    (otp,) = entry.outcome.open_slots
    assert otp.name == "challenge.response.value"
    assert events[-1].outcome.status is TurnStatus.REQUIRES_INPUT
    assert not any(isinstance(block, FormBlock) for block in events[-1].content)


async def test_the_otp_wait_is_kept_in_the_session_without_its_value() -> None:
    store = FakeKeyValueStore()
    orch, _ = _build_pmkisan_journey(
        compose=_FakeCompose("Please send the OTP."),
        invocation=RecordingActionInvocation(replies={ProviderAction.INIT: _CHALLENGE}),
        sessions=SessionStore(store),
    )

    await _collect(orch, _text_only(_turn("Money not received")))

    state = _saved_state(store)
    assert isinstance(state.forms["ask:0"], FormAwaitingInit)
    (kept,) = state.asks
    assert kept.status is AskStatus.OPEN
    otp = next(f for f in kept.fields if f.name == "challenge.response.value")
    assert otp.input_state is InputState.ASKED
    assert otp.value is None


async def test_init_is_not_sent_when_the_session_cannot_be_kept() -> None:
    """Without Redis the OTP's reply could never find the details again."""

    invocation = RecordingActionInvocation(replies={ProviderAction.INIT: _CHALLENGE})
    compose = _FakeCompose("unused")
    orch, _ = _build_pmkisan_journey(compose=compose, invocation=invocation)

    events = await _collect(orch, _text_only(_turn("Money not received")))

    assert invocation.calls == []
    assert compose.calls == 0
    assert events[-1].outcome.status is TurnStatus.UNAVAILABLE


_OTP_FIELD = "challenge.response.value"
_KISAN_COMPLAINT = an_ask(
    subject_categories=SubjectCategory.GRIEVANCE,
    interaction_type=InteractionType.ACT,
    scheme=Scheme(code="PM-KISAN", name="PM-KISAN"),
    action=ProviderAction.SUPPORT,
)


def _waiting_for_the_otp() -> SessionState:
    """Turn n left this: init sent, the details waiting, the OTP asked."""

    (otp,) = find_action_schema(PMKISAN_SUPPORT).init_fields()
    slots = (
        *build_field_slots(
            find_action_schema(PMKISAN_SUPPORT),
            provider=_PMKISAN_DESK,
            values=_PMKISAN_VALUES,
        ),
        Slot(otp.path, Missing(), field=otp),
    )
    details = FormSubmission(
        form_id="ask:0",
        context=PMKISAN_SUPPORT,
        submission_id="t0",
        values=tuple(
            FieldValue(name=name, value=value)
            for name, value in _PMKISAN_VALUES.items()
        ),
    )
    return SessionState(
        forms=with_init_awaited(
            {},
            details,
            provider=_PMKISAN_DESK,
            challenge_method=None,
            now=datetime.now(UTC),
        ),
        asks=(store_ask(_KISAN_COMPLAINT, slots, is_settled=False, asked=(otp.path,)),),
    )


def _settles_with_values(asks, *, values_by_ask, **_):
    """Real field slots from what the session and intent hold."""

    def frame(ask):
        return Frame(
            build_field_slots(
                find_action_schema(PMKISAN_SUPPORT),
                provider=_PMKISAN_DESK,
                values=values_by_ask.get(ask.id, {}),
            )
        )

    return tuple(AskSettlement(ask, Settled(frame(ask)), frame(ask)) for ask in asks)


def _build_otp_turn(store, *, otp: str | None, **overrides):
    store.values["c1:s1"] = _waiting_for_the_otp().model_dump_json()
    values = (ReadValue(field=_OTP_FIELD, value=otp),) if otp else ()
    return _build(
        intent=IntentClassification(
            open_ask_updates=(
                OpenAskUpdate(ask_id=0, status=OpenAskStatus.CONTINUES, values=values),
            )
        ),
        discovery=a_discovery(
            discovered(_KISAN_COMPLAINT, capabilities=(_PMKISAN_DESK,))
        ),
        forms=build_grievance_forms(),
        settle_asks=_settles_with_values,
        plan=_FakePlan(_ANSWERED_EVIDENCE),
        sessions=SessionStore(store),
        **overrides,
    )


async def test_the_otp_files_the_waiting_details() -> None:
    store = FakeKeyValueStore()
    invocation = RecordingActionInvocation({"case": {"ticketNo": "K-1"}})
    compose = _FakeCompose("Filed, ticket K-1 [1].")
    orch, _ = _build_otp_turn(store, otp="4821", compose=compose, invocation=invocation)

    await _collect(orch, _text_only(_turn("4821")))

    (call,) = invocation.calls
    assert call.action is ProviderAction.SUPPORT
    assert call.attributes["challenge"]["response"]["value"] == "4821"
    assert call.attributes["enrolmentId"] == "PMK1234567"
    (entry,) = compose.evidence.ask_evidences
    assert entry.is_served
    state = _saved_state(store)
    assert isinstance(state.forms["ask:0"], FormDone)
    assert state.asks[0].status is AskStatus.SETTLED
    assert "4821" not in store.values["c1:s1"]


async def test_a_reply_without_the_otp_asks_for_it_again() -> None:
    """No second init: the OTP already sent still works."""

    store = FakeKeyValueStore()
    invocation = RecordingActionInvocation()
    compose = _FakeCompose("Please send the OTP.")
    orch, _ = _build_otp_turn(store, otp=None, compose=compose, invocation=invocation)

    await _collect(orch, _text_only(_turn("I did not get it yet")))

    assert invocation.calls == []
    (entry,) = compose.evidence.ask_evidences
    (asked,) = entry.outcome.open_slots
    assert asked.name == _OTP_FIELD
    assert isinstance(_saved_state(store).forms["ask:0"], FormAwaitingInit)


async def test_a_wrong_otp_is_asked_again_with_the_reason() -> None:
    store = FakeKeyValueStore()
    invocation = RecordingActionInvocation(
        failure=ProviderActionFailedError(
            ProviderAction.SUPPORT,
            "openagrinet:Grievance",
            422,
            FailureClass.DEFECT,
        )
    )
    orch, _ = _build_otp_turn(
        store, otp="0000", compose=_FakeCompose("unused"), invocation=invocation
    )

    events = await _collect(orch, _text_only(_turn("0000")))

    finished = events[-1]
    assert finished.outcome.status is TurnStatus.REQUIRES_INPUT
    assert all(isinstance(block, TextBlock) for block in finished.content)
    state = _saved_state(store)
    assert isinstance(state.forms["ask:0"], FormAwaitingInit)
    assert state.asks[0].status is AskStatus.OPEN
