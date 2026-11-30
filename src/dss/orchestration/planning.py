"""The planner stage's settlement: which asks have what they need (ADR-0026).
Code, no model, so `run_turn` runs it beside moderation. The planner agent
works only on the asks it settles."""

from __future__ import annotations

from collections.abc import Sequence
from typing import assert_never

from dss.adapters.observability.tracing import set_current_span_attributes
from dss.core.intent.models import Ask, Intent
from dss.core.settlement.models import (
    AskSettlement,
    CannotServe,
    NeedsClarification,
    Settled,
    Settlement,
    Slot,
    Unresolved,
    Unservable,
)
from dss.core.shared.models import TextQuery, UserTurn
from dss.observability.stages import Stage
from dss.observability.trace_log import trace_component
from dss.orchestration.settlement import SettleAsks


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
