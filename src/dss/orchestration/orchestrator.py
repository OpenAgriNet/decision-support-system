"""The orchestrator — the live turn runner (design doc §4).

It holds the turn and calls each real component in order, then streams the
result to the transport. Components never call each other; every one takes
plain objects and returns plain objects, and this module is the only place
that knows the sequence. Order is code, not config.

    redaction                first — every stage below sees tags (ADR-0015)
          │
          ▼
    translate in             only for a language with a route (#174); every
          │                  stage below reads the route's language
          ▼
    intent ∥ moderation      run together — both need only the turn (ADR-0003)
          │
          ▼
      (gate on the verdict — the barrier)
          │  proceed
          ▼
      settle each ask         only a settled ask is searched (ADR-0023)
          │
          ▼
      provider discovery      read-only; may cross the barrier (see `turn.py`)
          │
          ▼
      planner agent           builds *and runs* the plan → `Evidence`
          │
          ▼
      response composer        `Evidence` → the prose a farmer reads
          │
          ▼
      TurnFinished

The understand phase (intent ∥ moderation, settlement, discovery, and the
barrier) is delegated to `turn.py:run_turn`, which already owns that
concurrency and is tested there. This runner adds what the transport needs
on top: the planner and composer, the event stream, the evidence writes, and
the mapping from a turn's findings to a contract outcome.

`Orchestrator.run` opens the turn's span and hands the turn to the path for
its input type. `TextPath` is the path for a sentence, in three layers: `run`
is the edge (redact, record, reveal kept values),
`orchestration/translation.py` translates in and out or passes through, and
`_run_core` runs the pipeline on tags only.

Nothing side-effecting runs until moderation has cleared — the planner is
reached only on `PROCEED`, and its own `select` tool waits on the `Verdict`
before it touches a provider.
"""

from __future__ import annotations

from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Container,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import aclosing, suppress
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

from dss.adapters.observability.tracing import (
    TurnRecorder,
    set_current_span_content,
    turn_span,
)
from dss.core.channel.localize import LocalizeText, localize_answer
from dss.core.channel.models import ClarificationText, ComposedAnswer
from dss.core.channel.service import (
    answer_for_unserved_asks,
    answer_from_evidence,
    no_match_answer,
    pick_lists,
)
from dss.core.forms.models import FlowEnding, FormDefinition
from dss.core.forms.registry import FormLookup
from dss.core.forms.service import offer_form
from dss.core.intent.models import AskId, Intent
from dss.core.moderation.messages import messages_for
from dss.core.moderation.models import ModerationDecision, Outcome
from dss.core.planner.evidence import (
    group_by_ask,
    merge_unsettled,
    with_filed_answers,
)
from dss.core.planner.models import Evidence, Verdict
from dss.core.policy.models import Policy
from dss.core.provider_discovery.models import DiscoveryResult
from dss.core.redaction.turn import texts_of, with_texts
from dss.core.redaction.visibility import StreamReveal, Visibility
from dss.core.settlement.ask_state import AskStatus, StoredAsk, store_ask
from dss.core.settlement.models import AskSettlement, NeedsClarification, Settlement
from dss.core.shared.models import (
    Cause,
    Claim,
    ClaimDelta,
    OutputBlock,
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
from dss.core.stream_response.citations import CitationNumbers
from dss.core.stream_response.service import ComposeStream
from dss.core.translation.service import EdgeTranslation, TurnTranslation
from dss.observability.stages import Stage
from dss.observability.trace_log import trace_component
from dss.orchestration.answer_stream import AnswerStream
from dss.orchestration.discovery import DiscoverProviders
from dss.orchestration.events import CoreEvent
from dss.orchestration.form_offer import find_forms
from dss.orchestration.plan import Plan
from dss.orchestration.redaction import RedactTexts
from dss.orchestration.session import Session, SessionBusy, Sessions
from dss.orchestration.settlement import SettleAsks
from dss.orchestration.stage_content import (
    asks_text,
    cited_sources_text,
    evidence_text,
)
from dss.orchestration.text_filing import FileTextForms, TextFiling
from dss.orchestration.translation import translate_in, translate_out
from dss.orchestration.turn import TurnResult, run_turn
from dss.ports.area_lookup import AreaLookup
from dss.ports.llm import LLMProvider
from dss.ports.prompts import PromptProvider
from dss.ports.scheme_catalog import SchemeCatalog
from dss.ports.sinks import TelemetrySink, TurnSink

# A moderation outcome is not a turn status: `CLARIFY` means the DSS understood
# and needs more from the farmer, which the contract calls `requires_input`.
_STATUS_FOR = {
    Outcome.REJECT: TurnStatus.REJECTED,
    Outcome.CLARIFY: TurnStatus.REQUIRES_INPUT,
    Outcome.NO_MATCH: TurnStatus.NO_MATCH,
}

# STUB(#86): no component reports confidence yet. The contract requires the
# field, so the runner supplies a number per status. Note these are not
# comparable — a refusal's certainty and an answer's certainty measure
# different things, which is the open question behind the field.
_STUB_CONFIDENCE = {
    TurnStatus.ANSWERED: 92,
    TurnStatus.PARTIALLY_ANSWERED: 74,
    TurnStatus.REJECTED: 98,
    TurnStatus.NO_MATCH: 88,
    TurnStatus.REQUIRES_INPUT: 80,
    TurnStatus.UNAVAILABLE: 0,
}


def outcome_for(
    status: TurnStatus,
    cause: Cause | None = None,
    *,
    retry_after_seconds: int | None = None,
) -> TurnOutcome:
    return TurnOutcome(
        status=status,
        cause=cause,
        confidence=_STUB_CONFIDENCE[status],
        retry_after_seconds=retry_after_seconds,
    )


@dataclass(frozen=True)
class Components:
    """The real components a turn runs through downstream of the understand
    phase, each already bound to its model, ports and config in the composition
    root. Swapping an implementation is a change there, not here.

    `redact` runs first, before anything else sees the turn. `discover` chains
    off intent inside `run_turn`; `plan` and `compose` run here, past the
    barrier.

    `compose` streams. There is no whole-answer variant: a caller who wants one
    body gets it by draining, which the transport already does. That keeps the
    runner ignorant of how its events are delivered — `ports/turn.py` keeps the
    transport's mode on the transport's side of the seam.

    `localize` renders system-authored text — refusals, clarification
    questions, the no-provider answers — in the turn's target language
    (ADR-0018). It is a no-op for English and falls back to the English text
    on any failure, so every call site below may lean on it unconditionally."""

    redact: RedactTexts
    discover: DiscoverProviders
    plan: Plan
    compose: ComposeStream
    localize: LocalizeText


class TurnPath[InputT: TurnInput](Protocol):
    """One input type's pipeline, from the turn as sent to the events the
    farmer reads."""

    def run(
        self,
        turn: UserTurn[InputT],
        *,
        ctx: TurnContext,
        recorder: TurnRecorder,
        session: Session,
    ) -> AsyncGenerator[TurnEvent]: ...


# `Any`: the table mixes input types, and the type checker cannot say that a
# value's input type equals its key. The boot check does.
type TurnPaths = Mapping[type[TurnInput], TurnPath[Any]]


class NoPathForInputTypeError(Exception):
    pass


class Orchestrator:
    """Satisfies `ports.turn.TurnRunner`. Opens the turn's span, then runs the
    path wired for the input type inside the turn's session."""

    def __init__(
        self,
        *,
        paths: TurnPaths,
        session_busy_answer: ComposedAnswer,
        sessions: Sessions,
    ) -> None:
        self._paths = paths
        self._session_busy_answer = session_busy_answer
        self._sessions = sessions

    async def run(
        self, turn: UserTurn[TurnInput], ctx: TurnContext
    ) -> AsyncIterator[TurnEvent]:
        # Opened around the whole turn so every span Pydantic AI makes inside it
        # — intent, moderation, planner, composer — lands under one trace with
        # the ids on its root. `run` is an async generator, so the span stays
        # open across the yields and closes when the consumer is done with it.
        with turn_span(
            trace_id=ctx.trace_id,
            message_id=ctx.message_id,
            session_id=ctx.session_id,
        ) as recorder:
            yield TurnStarted()
            path = self._path_for(type(turn.input))
            # One turn at a time per session, whatever its path.
            async with self._sessions.open(ctx) as opened:
                if isinstance(opened, SessionBusy):
                    yield self._session_busy(recorder)
                    return
                # `aclosing`: closing this generator does not reach the path's,
                # and a closed screen must close every model stream.
                async with aclosing(
                    path.run(turn, ctx=ctx, recorder=recorder, session=opened)
                ) as events:
                    async for event in events:
                        yield event

    def _path_for(self, input_type: type[TurnInput]) -> TurnPath[Any]:
        if input_type not in self._paths:
            raise NoPathForInputTypeError(input_type.__name__)
        return self._paths[input_type]

    # shortcut: not redacted, recorded or localized, since no path ran; the
    # turn record misses busy turns until a path answers them.
    def _session_busy(self, recorder: TurnRecorder) -> TurnFinished:
        finished = build_turn_finished(
            outcome_for(TurnStatus.UNAVAILABLE, Cause.TIMEOUT),
            self._session_busy_answer,
        )
        recorder.status(finished.outcome.status.value)
        return finished


def unrouted_input_types(
    routed: Container[type[TurnInput]], input_types: Iterable[type[TurnInput]]
) -> list[type[TurnInput]]:
    return [input_type for input_type in input_types if input_type not in routed]


@dataclass(frozen=True)
class _Redacted:
    turn: UserTurn[TextQuery]
    # The real values behind the tags, for the provider calls only.
    visibility: Visibility


class TextPath:
    """The path for a sentence: real intent, moderation, discovery, planner and
    composer, streamed to the transport."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        intent_llm: LLMProvider,
        moderation_llm: LLMProvider,
        prompts: PromptProvider,
        policies: Sequence[Policy],
        scheme_catalog: SchemeCatalog,
        nearest_max_km: float,
        components: Components,
        turns: TurnSink,
        telemetry: TelemetrySink,
        area_lookup: AreaLookup,
        clarification_text: ClarificationText,
        edge_translation: EdgeTranslation,
        forms: FormLookup,
        settle_asks: SettleAsks,
        file_text_forms: FileTextForms,
    ) -> None:
        self._intent_llm = intent_llm
        self._moderation_llm = moderation_llm
        self._prompts = prompts
        self._policies = policies
        # Required, not optional. An unmounted catalog is already
        # representable as an empty one, so defaulting here would make a
        # wiring mistake and a missing mount look identical.
        self._scheme_catalog = scheme_catalog
        self._nearest_max_km = nearest_max_km
        self._components = components
        self._turns = turns
        self._telemetry = telemetry
        self._area_lookup = area_lookup
        self._clarification_text = clarification_text
        self._edge_translation = edge_translation
        # Required: no packs is an empty registry, so a default would make a
        # wiring mistake look like a deployment that serves no forms.
        self._forms = forms
        self._settle_asks = settle_asks
        self._file_text_forms = file_text_forms

    async def run(
        self,
        turn: UserTurn[TextQuery],
        *,
        ctx: TurnContext,
        recorder: TurnRecorder,
        session: Session,
    ) -> AsyncGenerator[TurnEvent]:
        redacted = await self._redact_for_the_record(turn, ctx, recorder)
        translation = self._edge_translation.for_turn(redacted.turn)
        core_turn = await translate_in(
            redacted.turn, translation, trace_id=ctx.trace_id
        )
        async with aclosing(
            self._stream_to_farmer(
                core_turn,
                redacted,
                translation,
                ctx=ctx,
                recorder=recorder,
                session=session,
            )
        ) as events:
            async for event in events:
                yield event

    async def _redact_for_the_record(
        self, turn: UserTurn[TextQuery], ctx: TurnContext, recorder: TurnRecorder
    ) -> _Redacted:
        with trace_component(Stage.REDACTION, ctx.trace_id):
            redaction = await self._components.redact(
                texts_of(turn), transaction_id=turn.transaction_id
            )
        farmer_turn = with_texts(turn, redaction.texts)
        recorder.redacted(found=redaction.found, failed=redaction.failed)
        self._turns.opened(ctx, farmer_turn)
        return _Redacted(turn=farmer_turn, visibility=redaction.visibility)

    async def _stream_to_farmer(  # noqa: PLR0913
        self,
        core_turn: UserTurn[TextQuery],
        redacted: _Redacted,
        translation: TurnTranslation | None,
        *,
        ctx: TurnContext,
        recorder: TurnRecorder,
        session: Session,
    ) -> AsyncGenerator[TurnEvent]:
        # `aclosing` each layer: closing an async generator does not reach the
        # one it reads from, and a closed screen must close every model stream.
        async with (
            aclosing(
                self._run_core(
                    core_turn,
                    ctx=ctx,
                    recorder=recorder,
                    visibility=redacted.visibility,
                    session=session,
                )
            ) as core_events,
            aclosing(
                translate_out(core_events, translation, trace_id=ctx.trace_id)
            ) as translated_events,
            aclosing(
                reveal_to_farmer(
                    translated_events,
                    visibility=redacted.visibility,
                    recorder=recorder,
                    on_finished=partial(
                        self._record_finished,
                        ctx=ctx,
                        farmer_turn=redacted.turn,
                        recorder=recorder,
                    ),
                )
            ) as farmer_events,
        ):
            async for event in farmer_events:
                yield event

    async def _run_core(
        self,
        turn: UserTurn[TextQuery],
        *,
        ctx: TurnContext,
        recorder: TurnRecorder,
        visibility: Visibility,
        session: Session,
    ) -> AsyncGenerator[CoreEvent]:
        """The pipeline on a redacted turn. It yields tags only; `visibility` is
        for the planner's provider calls. A turn moderation let through keeps
        its asks in the session.
        """

        result = await self._understand(
            turn, ctx, session=session, visibility=visibility
        )
        if result.decision.outcome is not Outcome.PROCEED:
            yield await self._refusal(result.decision, turn)
            return

        self._record_asks(result.intent, ctx, recorder)
        filing = await self._file_forms_asked_in_text(
            turn,
            result,
            ctx=ctx,
            recorder=recorder,
            visibility=visibility,
            session=session,
        )
        session.update_forms(filing.records)
        result = _with_init_awaited(result, filing)
        # Before the no-match exit: a message that only drops a journey has no
        # asks, and the drop must still be kept.
        session.update_asks(
            (
                *_closed_asks_of(session.state.asks),
                *_asks_to_keep(result.settlements),
                *result.open_asks,
                *result.dropped_asks,
            )
        )
        if not result.intent.asks:
            yield await self._no_match(turn)
            return

        if filing.ending is not None:
            yield await self._fixed_reply(filing.ending, turn=turn)
            return

        # The turn keeps discovery for the settled asks only, so only those get a
        # form. The rest wait on the farmer. A text-only client's were filed.
        awaiting = (
            find_forms(result.discovery, self._forms) if turn.accepts_forms else {}
        )
        # Fixed text, as ADR-0018 has it, only when no ask needs a question.
        if result.is_every_ask_settled and _nobody_serves(result.discovery):
            yield await self._unserved_reply(result, turn=turn)
            return

        evidence = await self._settled_evidence(
            turn,
            _without_filed_asks(result, filing),
            ctx=ctx,
            visibility=visibility,
            awaiting=awaiting,
        )
        if filing.filed:
            evidence = with_filed_answers(evidence, filing.filed)
        if not result.is_every_ask_settled:
            evidence = merge_unsettled(result.settlements, settled=evidence)
        # `aclosing`: closing this generator does not reach the composer's.
        async with aclosing(
            compose_answer(
                evidence,
                turn=turn,
                compose=self._components.compose,
                localize=self._components.localize,
                ctx=ctx,
                recorder=recorder,
                pick_lists=pick_lists(evidence, self._clarification_text),
            )
        ) as events:
            async for event in events:
                yield event

    async def _file_forms_asked_in_text(  # noqa: PLR0913
        self,
        turn: UserTurn[TextQuery],
        result: TurnResult,
        *,
        ctx: TurnContext,
        recorder: TurnRecorder,
        visibility: Visibility,
        session: Session,
    ) -> TextFiling:
        if turn.accepts_forms:
            return TextFiling(filed=(), records=session.forms)
        return await self._file_text_forms(
            turn,
            result=result,
            ctx=ctx,
            recorder=recorder,
            session=session,
            visibility=visibility,
        )

    async def _fixed_reply(
        self, ending: FlowEnding, *, turn: UserTurn[TextQuery]
    ) -> TurnFinished:
        outcome = outcome_for(
            ending.status, ending.cause, retry_after_seconds=ending.retry_after_seconds
        )
        answer = await localize_answer(
            ending.answer, self._components.localize, turn=turn
        )
        return build_turn_finished(outcome, answer)

    async def _understand(
        self,
        turn: UserTurn[TextQuery],
        ctx: TurnContext,
        *,
        session: Session,
        visibility: Visibility,
    ) -> TurnResult:
        """Intent ∥ moderation, discovery chained off intent, and the barrier.
        `run_turn` blanks intent and discovery on any non-PROCEED outcome, so a
        refused turn surfaces neither."""

        result = await run_turn(
            turn,
            intent_llm=self._intent_llm,
            moderation_llm=self._moderation_llm,
            prompts=self._prompts,
            policies=self._policies,
            discover_providers=self._components.discover,
            area_lookup=self._area_lookup,
            scheme_catalog=self._scheme_catalog,
            nearest_max_km=self._nearest_max_km,
            settle_asks=self._settle_asks,
            session_asks=session.state.asks,
            visibility=visibility,
        )
        self._note("moderation", ctx, result.decision.outcome.value)
        return result

    async def _refusal(
        self, decision: ModerationDecision, turn: UserTurn[TextQuery]
    ) -> TurnFinished:
        outcome, refusal = refusal_for(decision)
        refusal = await localize_answer(refusal, self._components.localize, turn=turn)
        return build_turn_finished(outcome, refusal)

    def _record_asks(
        self, intent: Intent, ctx: TurnContext, recorder: TurnRecorder
    ) -> None:
        """After the moderation gate, so a refused turn's asks are not counted
        as something farmers asked for."""

        self._note("intent", ctx, _classified(intent))
        asks = intent.asks
        recorder.asked(
            categories=[ask.subject_category for ask in asks],
            interactions=[ask.interaction_type.value for ask in asks],
            subjects=[ask.agriculture_subjects or "" for ask in asks],
        )

    async def _no_match(self, turn: UserTurn[TextQuery]) -> TurnFinished:
        """Every reply is built per ask, so from zero asks it would be an empty
        bubble. Say so instead."""

        answer = await localize_answer(
            no_match_answer(), self._components.localize, turn=turn
        )
        return build_turn_finished(outcome_for(TurnStatus.NO_MATCH), answer)

    async def _settled_evidence(
        self,
        turn: UserTurn[TextQuery],
        result: TurnResult,
        *,
        ctx: TurnContext,
        visibility: Visibility,
        awaiting: Mapping[AskId, FormDefinition],
    ) -> Evidence:
        """The planner's evidence for the settled asks. With none to plan, or
        nobody to serve them, the planner is not called."""

        settled_asks = result.settled_asks
        if not settled_asks or _nobody_serves(result.discovery):
            return Evidence(
                ask_evidences=group_by_ask(settled_asks, results=(), failures=()),
            )
        return await self._plan(
            turn, result, ctx=ctx, visibility=visibility, awaiting=awaiting
        )

    async def _plan(
        self,
        turn: UserTurn[TextQuery],
        result: TurnResult,
        *,
        ctx: TurnContext,
        visibility: Visibility,
        awaiting: Mapping[AskId, FormDefinition],
    ) -> Evidence:
        """Past the barrier: the decision cleared, so the planner's `select`
        tool is free to call providers. The `Verdict` is how that clearance
        reaches the tool, which may be several model round-trips deep.

        Plans the settled asks only. The turn kept discovery for just those."""

        verdict = Verdict()
        verdict.set(result.decision)
        with trace_component(Stage.PLANNER, ctx.trace_id):
            evidence = await self._components.plan(
                turn,
                discovery=result.discovery,
                verdict=verdict,
                visibility=visibility,
                awaiting=awaiting,
            )
            set_current_span_content(
                input=asks_text(result.settled_asks),
                output=evidence_text(evidence),
            )
        return evidence

    async def _unserved_reply(
        self, result: TurnResult, *, turn: UserTurn[TextQuery]
    ) -> TurnFinished:
        """NO_MATCH: every ask was understood and settled, and nobody serves
        any of them."""

        answer = answer_for_unserved_asks(result.intent.asks, self._clarification_text)
        answer = await localize_answer(answer, self._components.localize, turn=turn)
        return build_turn_finished(outcome_for(TurnStatus.NO_MATCH), answer)

    def _record_finished(
        self,
        finished: TurnFinished,
        *,
        ctx: TurnContext,
        farmer_turn: UserTurn[TextQuery],
        recorder: TurnRecorder,
    ) -> None:
        """Record the terminal event, with its tags.

        The turn sink is required, so a failure here is deliberately not caught —
        answering while silently failing to record the turn is not a success
        worth having.

        Every way out of the core ends in a `TurnFinished`, which is why the
        span's `status` is set here rather than at each of them. It is set
        after the turn is recorded, so a turn whose record failed stays
        ``error``.
        """

        self._turns.closed(ctx, finished)
        recorder.status(finished.outcome.status.value)
        # The trace gets the redacted question and the tagged answer.
        recorder.content(
            query=farmer_turn.input.text, answer=spoken_text(finished.content)
        )

    def _note(self, stage: str, ctx: TurnContext, outcome: str) -> None:
        note_stage(self._telemetry, stage, ctx, outcome)


async def compose_answer(  # noqa: PLR0913
    evidence: Evidence,
    *,
    turn: UserTurn,
    compose: ComposeStream,
    localize: LocalizeText,
    ctx: TurnContext,
    recorder: TurnRecorder,
    pick_lists: Sequence[TextBlock] = (),
) -> AsyncGenerator[CoreEvent]:
    """The answer as the composer writes it, then its claim, the forms
    offered, and the outcome read off the evidence.

    Each pick list follows the claim. The composer asks the question. The
    list shows the exact choices."""

    answer_stream = AnswerStream()
    numbers = CitationNumbers(source.id for source in evidence.sources)
    async with aclosing(
        _write_answer(
            evidence,
            turn=turn,
            compose=compose,
            numbers=numbers,
            ctx=ctx,
        )
    ) as pieces:
        async for piece in pieces:
            yield answer_stream.add_piece(piece)

    answer = answer_from_evidence(numbers.composed, evidence)
    recorder.composed()
    # One block: the composer's prose is never split (`answer_from_evidence`).
    (block,) = answer.content
    yield answer_stream.claim(block, answer.sources)
    for definition in evidence.awaiting_forms:
        yield answer_stream.add_block(offer_form(definition))
    # Streamed, like the composer's text: the farmer's copy of a text block is
    # rebuilt from its pieces.
    for pick_list in pick_lists:
        yield answer_stream.add_piece(await localize(pick_list.text, turn=turn))
        yield answer_stream.claim(pick_list, ())

    status, cause = _status_for(evidence)
    yield answer_stream.finish(outcome_for(status, cause))


async def _write_answer(
    evidence: Evidence,
    *,
    turn: UserTurn,
    compose: ComposeStream,
    numbers: CitationNumbers,
    ctx: TurnContext,
) -> AsyncGenerator[str]:
    """The composer's pieces, renumbered. A failure mid-stream propagates:
    the pieces already yielded cannot be recalled, so there is no retry to
    make and nothing to roll back."""

    # The span stays open across the yields, so it measures the whole
    # writing rather than closing on the first piece.
    with trace_component(Stage.COMPOSER, ctx.trace_id):
        # `aclosing`: a farmer who closes the screen mid-answer must close
        # the model's stream too, and closing an async generator does not
        # reach the one it relays from.
        async with (
            aclosing(compose(evidence, turn=turn)) as written,
            aclosing(numbers.renumber(written)) as pieces,
        ):
            async for piece in pieces:
                yield piece
        set_current_span_content(
            input=cited_sources_text(evidence, numbers.cited),
            output=numbers.composed,
        )


async def reveal_to_farmer(
    events: AsyncIterator[CoreEvent],
    *,
    visibility: Visibility,
    recorder: TurnRecorder,
    on_finished: Callable[[TurnFinished], None],
) -> AsyncGenerator[TurnEvent]:
    """The turn's events as the farmer reads them, with their own values in
    place of the tags. ``on_finished`` records the terminal event with its
    tags, before the farmer's copy is made."""

    shown = StreamReveal(visibility)
    answer_stream = AnswerStream()
    has_first_delta = False
    async for event in events:
        match event:
            case ClaimDelta(text=text):
                if not has_first_delta:
                    recorder.first_delta()
                    has_first_delta = True
                if piece := shown.feed(text):
                    yield answer_stream.add_piece(piece)
            case Claim(content=TextBlock() | RefusalBlock() as block, sources=sources):
                if rest := shown.flush():
                    yield answer_stream.add_piece(rest)
                yield answer_stream.claim(block, sources)
            case Claim(content=block):
                yield answer_stream.add_block(block)
            case TurnFinished():
                on_finished(event)
                # A streamed reply ends on what the farmer was streamed; a
                # fixed one reaches the edge whole, with no claims before it.
                yield (
                    answer_stream.finish(event.outcome)
                    if answer_stream.has_claims
                    else _reveal_finished(event, visibility)
                )


def note_stage(
    telemetry: TelemetrySink, stage: str, ctx: TurnContext, outcome: str
) -> None:
    """Telemetry is optional (`ports/sinks.py`), so losing a span must never
    cost the farmer an answer."""

    # An optional sink may fail any way it likes.
    with suppress(Exception):
        telemetry.stage(stage, ctx, outcome)


def build_turn_finished(outcome: TurnOutcome, answer: ComposedAnswer) -> TurnFinished:
    return TurnFinished(outcome=outcome, content=answer.content, sources=answer.sources)


def _reveal_finished(finished: TurnFinished, visibility: Visibility) -> TurnFinished:
    if not visibility.values:
        return finished
    return finished.model_copy(
        update={
            "content": tuple(_revealed(block, visibility) for block in finished.content)
        }
    )


def spoken_text(blocks: Sequence[OutputBlock]) -> list[str]:
    """What the farmer reads. A block with no words, such as a form, adds none."""

    return [
        block.text for block in blocks if isinstance(block, TextBlock | RefusalBlock)
    ]


def _revealed(block: OutputBlock, visibility: Visibility) -> OutputBlock:
    """Only words can hold a tag, so only a block with words changes."""

    match block:
        case TextBlock() | RefusalBlock():
            return block.model_copy(update={"text": visibility.reveal(block.text)})
    return block


def _asks_to_keep(settlements: Sequence[AskSettlement]) -> tuple[StoredAsk, ...]:
    return tuple(
        store_ask(
            ask_settlement.ask,
            ask_settlement.frame.slots,
            is_settled=ask_settlement.is_settled,
            asked=_asked_this_turn(ask_settlement.settlement),
        )
        for ask_settlement in settlements
    )


def _with_init_awaited(result: TurnResult, filing: TextFiling) -> TurnResult:
    """An ask whose init went out now waits on the farmer for the OTP."""

    waiting = {settled.ask.id: settled for settled in filing.awaiting_init}
    settlements = tuple(
        waiting.get(settled.ask.id, settled) for settled in result.settlements
    )
    return result.model_copy(update={"settlements": settlements})


def _without_filed_asks(result: TurnResult, filing: TextFiling) -> TurnResult:
    """The planner never sees an ask that filing took."""

    planned_ids = frozenset(
        discovered.ask.id
        for discovered in result.discovery.asks
        if discovered.ask.id not in filing.handled_ask_ids
    )
    return result.model_copy(
        update={"discovery": result.discovery.narrowed_to(planned_ids)}
    )


def _closed_asks_of(stored: Sequence[StoredAsk]) -> tuple[StoredAsk, ...]:
    """Kept as they are: a turn never reopens or rewrites a closed ask."""

    return tuple(ask for ask in stored if ask.status is not AskStatus.OPEN)


def _asked_this_turn(settlement: Settlement) -> frozenset[str]:
    if isinstance(settlement, NeedsClarification):
        return frozenset(slot.name for slot in settlement.open_slots)
    return frozenset()


def _nobody_serves(discovery: DiscoveryResult) -> bool:
    """Whether discovery found anyone for any ask. An empty dict, or one whose
    values are all empty tuples, both mean nobody: a Direct answer lands in
    `answers`, an OnDemand capability in `capabilities`, and neither being
    present for any ask is the no-match the composer would otherwise be asked to
    narrate from nothing."""

    return not discovery.serves_any_ask


def _status_for(evidence: Evidence) -> tuple[TurnStatus, Cause | None]:
    """Map what the loop actually gathered to a contract outcome. Reads facts
    off `Evidence` — it invents no rule, so no business `if` escapes `core/`:

    - an ask awaits a form → `requires_input`: the farmer's next turn fills
      it in, whatever else was answered.
    - an ask needs clarification → `requires_input`: the farmer's next turn
      answers the question.
    - no results, but provider calls failed → the providers exist but could
      not be reached: `unavailable`, which the transport reports as a
      retryable error.
    - no results, no provider failures → nobody served it after all:
      `no_match`.
    - some asks unserved → `partially_answered` (design v2 §6.2).
    - every ask served → `answered`.
    """

    if evidence.awaiting_forms or evidence.needs_clarification:
        return TurnStatus.REQUIRES_INPUT, None
    if not evidence.has_any_result:
        if evidence.has_provider_failure:
            return TurnStatus.UNAVAILABLE, Cause.PROVIDER_UNAVAILABLE
        return TurnStatus.NO_MATCH, None
    if evidence.unserved_asks:
        return TurnStatus.PARTIALLY_ANSWERED, None
    return TurnStatus.ANSWERED, None


def _classified(intent: Intent) -> str:
    """A non-personal summary for telemetry: which categories the turn asked
    about, never the question itself."""

    return ",".join(ask.subject_category for ask in intent.asks) or "unclassified"


def refusal_for(decision: ModerationDecision) -> tuple[TurnOutcome, ComposedAnswer]:
    """Turn a moderation decision into what the farmer reads.

    The wording comes from `core/moderation/messages.py` rather than from here —
    the runner does not write prose. A `NO_MATCH` decision falls back to the
    composer's own no-match answer when moderation supplies no message.
    """

    status = _STATUS_FOR[decision.outcome]
    cause = Cause(decision.reason_code.value) if decision.reason_code else None
    texts = messages_for(decision)

    if not texts:
        return outcome_for(status, cause), no_match_answer()
    return outcome_for(status, cause), ComposedAnswer(
        content=tuple(RefusalBlock(text=text) for text in texts)
    )
