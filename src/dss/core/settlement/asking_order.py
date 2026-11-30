"""The order a farmer is asked for a form's fields. Code, not the planner or
the composer, decides it: what init does not need first, then what init
needs, so the OTP is sent only once the rest is in.

No field is named here. Which fields init needs comes from the scheme's init
schema, so a renamed or missing field changes the order, never fails it."""

from __future__ import annotations

from collections.abc import Sequence

from dss.core.forms.models import ActionSchema, FieldSource
from dss.core.settlement.models import Slot


def fields_init_needs(init_schema: ActionSchema | None) -> frozenset[str]:
    """None for a scheme with no init: everything is asked at once."""

    if init_schema is None:
        return frozenset()
    return frozenset(field.path for field in init_schema.request_fields())


def find_next_slots_to_ask(
    slots: Sequence[Slot], *, fields_init_needs: frozenset[str]
) -> tuple[Slot, ...]:
    """Empty when every farmer field is in: init or filing comes next."""

    open_fields = [slot for slot in slots if _is_open_farmer_field(slot)]
    for_init = tuple(slot for slot in open_fields if slot.name in fields_init_needs)
    before_init = tuple(slot for slot in open_fields if slot not in for_init)
    return before_init or for_init


def _is_open_farmer_field(slot: Slot) -> bool:
    return (
        slot.field is not None
        and slot.field.source is FieldSource.FARMER
        and not slot.state.is_settled
    )
