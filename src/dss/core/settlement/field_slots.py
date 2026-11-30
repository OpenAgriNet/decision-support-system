"""A form's fields as slots, so a client that can't show the form is asked
for them in text. Each field's source says who fills it."""

from __future__ import annotations

from dss.core.forms.models import ActionField, ActionSchema, FieldSource
from dss.core.settlement.models import Missing, Resolved, Slot, SlotState

# Provider fields come from discovery, the OTP once init has run.
_SOURCES_WITH_A_SLOT = frozenset({FieldSource.FIXED, FieldSource.FARMER})


def build_field_slots(schema: ActionSchema) -> tuple[Slot, ...]:
    """In the schema's order."""

    return tuple(
        Slot(field.path, _starting_state(field), field=field)
        for field in schema.must_send
        if field.source in _SOURCES_WITH_A_SLOT
    )


def _starting_state(field: ActionField) -> SlotState:
    if field.source is FieldSource.FIXED:
        return Resolved(field.allowed_values[0])
    return Missing()
