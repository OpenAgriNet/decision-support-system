"""A form's fields as slots, so a client that can't show the form is asked
for them in text. Each field's source says who fills it."""

from __future__ import annotations

from collections.abc import Mapping

from dss.core.forms.models import ActionField, ActionSchema, FieldSource, JsonScalar
from dss.core.forms.service import breaks_its_rules, provider_value
from dss.core.provider_discovery.models import ProviderCapability
from dss.core.settlement.models import Missing, Resolved, Slot, SlotState


def build_field_slots(
    schema: ActionSchema,
    *,
    provider: ProviderCapability,
    values: Mapping[str, JsonScalar] | None = None,
) -> tuple[Slot, ...]:
    """In the schema's order. `provider` is the one discovery found for the
    ask; `values` are what the farmer gave on earlier turns, by field name.
    The OTP has no slot until init has run."""

    given = values or {}
    return tuple(
        Slot(field.path, _starting_state(field, provider, given), field=field)
        for field in schema.must_send
        if field.source is not FieldSource.INIT
    )


def _starting_state(
    field: ActionField,
    provider: ProviderCapability,
    given: Mapping[str, JsonScalar],
) -> SlotState:
    match field.source:
        case FieldSource.FIXED:
            return Resolved(field.allowed_values[0])
        # Today's provider, not a stored one: discovery may rank another first.
        case FieldSource.PROVIDER:
            return Resolved(provider_value(field.path, provider))
        case _ if _is_usable(field, given.get(field.path)):
            return Resolved(given[field.path])
        case _:
            return Missing()


def _is_usable(field: ActionField, value: JsonScalar | None) -> bool:
    """A value that breaks the field's rules is asked again, as on the form."""

    return value is not None and not breaks_its_rules(field, str(value))
