"""Tier 1 — a form's fields as slots, built from its action schema."""

from __future__ import annotations

from dss.core.forms.models import ValidSubmission
from dss.core.forms.service import validate_submission
from dss.core.intent.models import AskId
from dss.core.settlement.field_slots import (
    build_field_slots,
    submission_from_slots,
    text_form_id,
)
from dss.core.settlement.models import Missing, Resolved
from tests.support.grievance_pack import (
    PMKISAN_SUPPORT,
    build_grievance_forms,
    find_action_schema,
)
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


def test_an_otp_given_after_init_is_a_slot() -> None:
    """Asked only once init has run, so a value for it means init ran."""

    slots = build_field_slots(
        _SCHEMA, provider=_DESK, values={"challenge.response.value": "4821"}
    )

    otp = next(slot for slot in slots if slot.name == "challenge.response.value")
    assert otp.state == Resolved("4821")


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


def _filled_slots():
    return build_field_slots(
        _SCHEMA,
        provider=_DESK,
        values={
            "enrolmentId": "PMK1234567",
            "grievance.category.code": "G001",
            "grievance.description": "Money not received",
        },
    )


def test_filled_slots_make_the_forms_submission() -> None:
    """The text path sends what the form path would: the farmer's fields,
    checked by the same rules."""

    submission = submission_from_slots(
        PMKISAN_SUPPORT, _filled_slots(), form_id="ask:2", submission_id="m-1"
    )

    assert isinstance(
        validate_submission(submission, build_grievance_forms()), ValidSubmission
    )
    assert {value.name: value.value for value in submission.values} == {
        "enrolmentId": "PMK1234567",
        "grievance.category.code": "G001",
        "grievance.description": "Money not received",
    }


def test_a_submission_holds_only_the_farmers_fields() -> None:
    """Fixed and provider values are filled again when the call is built."""

    submission = submission_from_slots(
        PMKISAN_SUPPORT, _filled_slots(), form_id="ask:2", submission_id="m-1"
    )

    names = {value.name for value in submission.values}
    assert not names & {"scheme.code", "provider.id", "informationMode"}


def test_a_text_journeys_form_is_named_by_its_ask() -> None:
    assert text_form_id(AskId(2)) == "ask:2"
