"""A form's fields as slots, so a client that can't show the form is asked
for them in text. Each field's source says who fills it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from dss.core.forms.models import (
    ActionField,
    ActionSchema,
    FieldSource,
    FieldValue,
    FormContext,
    FormSubmission,
    JsonScalar,
)
from dss.core.forms.service import breaks_its_rules, provider_value
from dss.core.intent.models import AskId
from dss.core.provider_discovery.models import ProviderCapability
from dss.core.settlement.models import Missing, Resolved, Slot, SlotState


def build_field_slots(
    schema: ActionSchema,
    *,
    provider: ProviderCapability,
    values: Mapping[str, JsonScalar] | None = None,
) -> tuple[Slot, ...]:
    """In the schema's order. `provider` is the one discovery found for the
    ask; `values` are what the farmer gave, by field name. The OTP has no slot
    until it is given: it is asked only once init has run."""

    given = values or {}
    return tuple(
        Slot(field.path, _starting_state(field, provider, given), field=field)
        for field in schema.must_send
        if field.source is not FieldSource.INIT
        or _is_usable(field, given.get(field.path))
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


def text_form_id(ask_id: AskId) -> str:
    """A text journey's form is never offered, so its ask names it."""

    return f"ask:{ask_id}"


def submission_from_slots(
    context: FormContext,
    slots: Sequence[Slot],
    *,
    form_id: str,
    submission_id: str,
) -> FormSubmission:
    """The form as the farmer would have sent it: their resolved fields only.
    Fixed and provider fields are filled again when the call is built."""

    return FormSubmission(
        form_id=form_id,
        context=context,
        submission_id=submission_id,
        values=tuple(
            FieldValue(name=slot.name, value=str(slot.state.value))
            for slot in slots
            if _is_the_farmers(slot) and isinstance(slot.state, Resolved)
        ),
    )


def _is_the_farmers(slot: Slot) -> bool:
    return slot.field is not None and slot.field.source is FieldSource.FARMER


def init_values_from_slots(slots: Sequence[Slot]) -> dict[str, str]:
    """What the farmer typed once init had run (the OTP), by field name."""

    return {
        slot.name: str(slot.state.value)
        for slot in slots
        if slot.field is not None
        and slot.field.source is FieldSource.INIT
        and isinstance(slot.state, Resolved)
    }
