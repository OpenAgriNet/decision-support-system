"""A form's fields as slots, so a client that can't show the form is asked
for them in text. Each field's source says who fills it."""

from __future__ import annotations

from dss.core.forms.models import ActionField, ActionSchema, FieldSource
from dss.core.forms.service import provider_value
from dss.core.provider_discovery.models import ProviderCapability
from dss.core.settlement.models import Missing, Resolved, Slot, SlotState


def build_field_slots(
    schema: ActionSchema, *, provider: ProviderCapability
) -> tuple[Slot, ...]:
    """In the schema's order. `provider` is the one discovery found for the
    ask. The OTP has no slot until init has run."""

    return tuple(
        Slot(field.path, _starting_state(field, provider), field=field)
        for field in schema.must_send
        if field.source is not FieldSource.INIT
    )


def _starting_state(field: ActionField, provider: ProviderCapability) -> SlotState:
    match field.source:
        case FieldSource.FIXED:
            return Resolved(field.allowed_values[0])
        case FieldSource.PROVIDER:
            return Resolved(provider_value(field.path, provider))
        case _:
            return Missing()
