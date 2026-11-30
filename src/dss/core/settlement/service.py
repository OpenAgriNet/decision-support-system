from __future__ import annotations

from collections.abc import Callable, Sequence

from dss.core.intent.models import Ask
from dss.core.settlement.ask_slots import frame_for
from dss.core.settlement.asking_order import find_next_slots_to_ask
from dss.core.settlement.models import (
    AskRequirements,
    AskSettlement,
    CannotServe,
    Frame,
    NeedsClarification,
    Settled,
    Settlement,
    Slot,
)


def settle_asks(
    asks: Sequence[Ask], *, requirements_for: Callable[[Ask], AskRequirements]
) -> tuple[AskSettlement, ...]:
    """One per ask, in ask order."""

    return tuple(
        AskSettlement(ask, settle(frame_for(ask, requirements_for(ask))))
        for ask in asks
    )


def settle(
    frame: Frame, *, fields_init_needs: frozenset[str] = frozenset()
) -> Settlement:
    """A form's fields are asked only once intent's slots are in, and then by
    the asking order, a group at a time."""

    ending_slot = frame.ending_slot
    if ending_slot is not None:
        return CannotServe(ending_slot)
    slots_to_ask = _open_intent_slots(frame) or find_next_slots_to_ask(
        frame.slots, fields_init_needs=fields_init_needs
    )
    if slots_to_ask:
        return NeedsClarification(slots_to_ask)
    return Settled(frame)


def _open_intent_slots(frame: Frame) -> tuple[Slot, ...]:
    return tuple(slot for slot in frame.open_slots if slot.field is None)
