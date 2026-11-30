"""Settlement in a turn: which asks have what they need. `run_turn` calls it
after discovery, beside moderation (ADR-0026). The wiring hands settlement
the facts it needs about each ask: what the schema packs say of a place, and
which forms the ask's category has. Settlement itself reads no pack and no
registry."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from functools import partial
from typing import assert_never

from dss.adapters.observability.tracing import set_current_span_attributes
from dss.core.forms.models import FormContext
from dss.core.intent.models import Ask, Intent, SubjectCategory
from dss.core.provider_discovery.models import CapabilityIndex, NetworkSchemaType
from dss.core.provider_discovery.service import (
    CapabilityIndexSource,
    capability_types_for,
)
from dss.core.schema_packs.service import is_place_needed
from dss.core.settlement import service as settlement
from dss.core.settlement.models import (
    AskRequirements,
    AskSettlement,
    CannotServe,
    NeedsClarification,
    Settled,
    Settlement,
    Slot,
    Unresolved,
    Unservable,
)
from dss.core.settlement.requirements import build_ask_requirements
from dss.core.shared.models import TextQuery, UserTurn
from dss.observability.stages import Stage
from dss.observability.trace_log import trace_component

# One per ask, in ask order.
type SettleAsks = Callable[[Sequence[Ask]], tuple[AskSettlement, ...]]


# A category's forms.
type FormContextLookup = Callable[[SubjectCategory], Iterable[FormContext]]


def build_settle_asks(
    index: CapabilityIndexSource, contexts_for: FormContextLookup
) -> SettleAsks:
    """Reads the index on every turn. It can refresh while the app runs."""

    def settle(asks: Sequence[Ask]) -> tuple[AskSettlement, ...]:
        requirements_for = partial(
            _read_ask_requirements,
            index=index.current(),
            place_bound_types=index.place_bound_types(),
            contexts_for=contexts_for,
        )
        return settlement.settle_asks(asks, requirements_for=requirements_for)

    return settle


def _read_ask_requirements(
    ask: Ask,
    *,
    index: CapabilityIndex,
    place_bound_types: Collection[NetworkSchemaType],
    contexts_for: FormContextLookup,
) -> AskRequirements:
    pack_types = capability_types_for(ask, index)
    return build_ask_requirements(
        ask,
        needs_place=is_place_needed(pack_types, place_bound_types),
        forms=contexts_for(ask.subject_categories),
    )


def settle_each_ask(
    intent: Intent, turn: UserTurn[TextQuery], *, settle_asks: SettleAsks
) -> tuple[AskSettlement, ...]:
    with trace_component(Stage.SETTLEMENT, turn.transaction_id):
        settlements = settle_asks(intent.asks)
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
