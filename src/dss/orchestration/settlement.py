"""Settlement in a turn: which asks have what they need. `run_turn` calls it
after discovery, beside moderation (ADR-0027). The wiring hands settlement
the facts it needs about each ask: what the schema packs say of a place, and
which forms the ask's category has, and, for a client that can't show forms,
the form's fields and who serves it. Settlement itself reads no pack and no
registry."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Protocol, assert_never

from dss.adapters.observability.tracing import set_current_span_attributes
from dss.core.forms.models import ActionSchema, FormContext, JsonScalar
from dss.core.forms.registry import FormRegistry
from dss.core.intent.models import Ask, AskId, Intent
from dss.core.provider_discovery.models import (
    CapabilityIndex,
    DiscoveryResult,
    NetworkSchemaType,
    ProviderCapability,
)
from dss.core.provider_discovery.service import (
    CapabilityIndexSource,
    capability_types_for,
)
from dss.core.schema_packs.service import is_place_needed
from dss.core.settlement import service as settlement
from dss.core.settlement.ask_slots import frame_for
from dss.core.settlement.asking_order import fields_init_needs
from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import (
    AskRequirements,
    AskSettlement,
    CannotServe,
    Frame,
    NeedsClarification,
    Settled,
    Settlement,
    Slot,
    Unresolved,
    Unservable,
)
from dss.core.settlement.requirements import build_ask_requirements
from dss.core.shared.models import ProviderAction, TextQuery, UserTurn
from dss.observability.stages import Stage
from dss.observability.trace_log import trace_component
from dss.orchestration.form_offer import form_context_for


class SettleAsks(Protocol):
    """One per ask, in ask order."""

    def __call__(
        self,
        asks: Sequence[Ask],
        *,
        discovery: DiscoveryResult,
        accepts_forms: bool,
        values_by_ask: Mapping[AskId, Mapping[str, JsonScalar]],
    ) -> tuple[AskSettlement, ...]: ...


def build_settle_asks(index: CapabilityIndexSource, forms: FormRegistry) -> SettleAsks:
    """Reads the index on every turn. It can refresh while the app runs."""

    def settle(
        asks: Sequence[Ask],
        *,
        discovery: DiscoveryResult,
        accepts_forms: bool,
        values_by_ask: Mapping[AskId, Mapping[str, JsonScalar]],
    ) -> tuple[AskSettlement, ...]:
        requirements_for = partial(
            _read_ask_requirements,
            index=index.current(),
            place_bound_types=index.place_bound_types(),
            forms=forms,
        )
        return tuple(
            _settle_ask(
                ask,
                frame_for(ask, requirements_for(ask)),
                # A client that shows forms gets the form, as before.
                text_form=None
                if accepts_forms
                else _find_text_form(ask, discovery=discovery, forms=forms),
                values=values_by_ask.get(ask.id, {}),
            )
            for ask in asks
        )

    return settle


@dataclass(frozen=True)
class _TextForm:
    """A form asked as questions: its fields, who serves it, and what its
    init needs."""

    schema: ActionSchema
    provider: ProviderCapability
    fields_init_needs: frozenset[str]


def _settle_ask(
    ask: Ask,
    frame: Frame,
    *,
    text_form: _TextForm | None,
    values: Mapping[str, JsonScalar],
) -> AskSettlement:
    """`values`: what the farmer gave on earlier turns."""

    if text_form is None:
        return AskSettlement(ask, settlement.settle(frame), frame)
    fields = build_field_slots(
        text_form.schema, provider=text_form.provider, values=values
    )
    with_fields = Frame(slots=(*frame.slots, *fields))
    return AskSettlement(
        ask,
        settlement.settle(with_fields, fields_init_needs=text_form.fields_init_needs),
        with_fields,
    )


def _find_text_form(
    ask: Ask, *, discovery: DiscoveryResult, forms: FormRegistry
) -> _TextForm | None:
    """None until intent's slots name one form, or when nobody serves it."""

    context = form_context_for(ask)
    schema = forms.action_schema(context) if context else None
    provider = _best_provider_for(ask, discovery)
    if context is None or schema is None or provider is None:
        return None
    return _TextForm(
        schema=schema,
        provider=provider,
        fields_init_needs=fields_init_needs(forms.action_schema(_init_of(context))),
    )


def _best_provider_for(
    ask: Ask, discovery: DiscoveryResult
) -> ProviderCapability | None:
    # Discovery ranks the sender's preferred provider first.
    discovered = discovery.find(ask.id)
    if discovered is None or not discovered.capabilities:
        return None
    return discovered.capabilities[0]


def _init_of(context: FormContext) -> FormContext:
    return context.model_copy(update={"action": ProviderAction.INIT.value})


def _read_ask_requirements(
    ask: Ask,
    *,
    index: CapabilityIndex,
    place_bound_types: Collection[NetworkSchemaType],
    forms: FormRegistry,
) -> AskRequirements:
    pack_types = capability_types_for(ask, index)
    return build_ask_requirements(
        ask,
        needs_place=is_place_needed(pack_types, place_bound_types),
        forms=forms.contexts_for(ask.subject_categories),
    )


def settle_each_ask(
    intent: Intent,
    turn: UserTurn[TextQuery],
    *,
    settle_asks: SettleAsks,
    discovery: DiscoveryResult,
    values_by_ask: Mapping[AskId, Mapping[str, JsonScalar]],
) -> tuple[AskSettlement, ...]:
    with trace_component(Stage.SETTLEMENT, turn.transaction_id):
        settlements = settle_asks(
            intent.asks,
            discovery=discovery,
            accepts_forms=turn.accepts_forms,
            values_by_ask=values_by_ask,
        )
        set_current_span_attributes(**_settlement_attributes(settlements))
    return settlements


def settled_asks_of(settlements: Sequence[AskSettlement]) -> tuple[Ask, ...]:
    return tuple(
        ask_settlement.ask
        for ask_settlement in settlements
        if ask_settlement.is_settled
    )


def _settlement_attributes(
    settlements: Sequence[AskSettlement],
) -> dict[str, str | int]:
    """Slot names and states only, never a value: a value is the farmer's own
    words, and `dss.` keys reach the shared database."""

    waits = [
        f"ask {ask_settlement.ask.id} "
        f"({ask_settlement.ask.subject_category}): "
        f"{_wait_of(ask_settlement.settlement)}"
        for ask_settlement in settlements
    ]

    def count(kind: type[Settlement]) -> int:
        return sum(
            isinstance(ask_settlement.settlement, kind)
            for ask_settlement in settlements
        )

    return {
        "dss.settlement.settled": count(Settled),
        "dss.settlement.needs_clarification": count(NeedsClarification),
        "dss.settlement.cannot_serve": count(CannotServe),
        "dss.settlement.asks": "; ".join(waits),
    }


def _wait_of(settlement: Settlement) -> str:
    match settlement:
        case Settled():
            return "settled"
        case NeedsClarification(open_slots=slots):
            return ", ".join(_slot_state(slot) for slot in slots)
        case CannotServe(slot=slot):
            return _slot_state(slot)
        case unknown:
            assert_never(unknown)


def _slot_state(slot: Slot) -> str:
    match slot.state:
        case Unresolved(reason=reason) | Unservable(reason=reason):
            return f"{slot.name} {reason.value}"
        case state:
            return f"{slot.name} {type(state).__name__.lower()}"
