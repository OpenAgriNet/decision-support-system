"""Tier 1 — a form's fields as slots, built from its action schema."""

from __future__ import annotations

from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import Missing, Resolved
from tests.support.grievance_pack import PMKISAN_SUPPORT, find_action_schema
from tests.support.providers import build_capability

_SCHEMA = find_action_schema(PMKISAN_SUPPORT)
_DESK = build_capability(provider_id="kisan-desk", provider_name="PM-KISAN Desk")


def _slots():
    return build_field_slots(_SCHEMA, provider=_DESK)


def _slot(name: str):
    return next(slot for slot in _slots() if slot.name == name)


def test_a_fixed_field_is_resolved_from_the_schema() -> None:
    assert _slot("scheme.code").state == Resolved("PM-KISAN")


def test_a_provider_field_is_resolved_from_the_discovered_provider() -> None:
    assert _slot("provider.id").state == Resolved("kisan-desk")
    assert _slot("provider.descriptor.name").state == Resolved("PM-KISAN Desk")


def test_a_farmer_field_starts_missing() -> None:
    assert _slot("enrolmentId").state == Missing()


def test_each_slot_keeps_its_field_in_the_schemas_order() -> None:
    assert [slot.name for slot in _slots()] == [
        "informationMode",
        "scheme.code",
        "provider.id",
        "provider.descriptor.name",
        "enrolmentId",
        "grievance.category.code",
        "grievance.description",
        "challenge.response.method",
    ]
    assert _slot("enrolmentId").field.pattern == "^[A-Za-z0-9]+$"


def test_the_otp_is_not_a_slot_until_init_has_run() -> None:
    names = {slot.name for slot in _slots()}

    assert "challenge.response.value" not in names


def test_a_farmer_field_given_on_an_earlier_turn_is_resolved() -> None:
    slots = build_field_slots(
        _SCHEMA, provider=_DESK, values={"enrolmentId": "PMK1234567"}
    )

    enrolment = next(slot for slot in slots if slot.name == "enrolmentId")
    assert enrolment.state == Resolved("PMK1234567")


def test_a_stored_provider_value_does_not_beat_todays_provider() -> None:
    """Discovery may rank another desk first today."""

    slots = build_field_slots(_SCHEMA, provider=_DESK, values={"provider.id": "old"})

    provider = next(slot for slot in slots if slot.name == "provider.id")
    assert provider.state == Resolved("kisan-desk")


def test_a_given_value_that_breaks_its_fields_rule_is_asked_again() -> None:
    """The text path checks a value as the form path does. "PMK 12" is too
    short for an enrolment ID."""

    slots = build_field_slots(_SCHEMA, provider=_DESK, values={"enrolmentId": "PM1"})

    enrolment = next(slot for slot in slots if slot.name == "enrolmentId")
    assert enrolment.state == Missing()


def test_a_choice_outside_the_fields_options_is_asked_again() -> None:
    slots = build_field_slots(
        _SCHEMA, provider=_DESK, values={"grievance.category.code": "WEATHER"}
    )

    category = next(slot for slot in slots if slot.name == "grievance.category.code")
    assert category.state == Missing()
