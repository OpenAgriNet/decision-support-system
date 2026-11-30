"""Tier 1 — a form's fields as slots, built from its action schema."""

from __future__ import annotations

from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import Missing, Resolved
from tests.support.grievance_pack import PMKISAN_SUPPORT, find_action_schema

_SCHEMA = find_action_schema(PMKISAN_SUPPORT)


def _slot(name: str):
    return next(slot for slot in build_field_slots(_SCHEMA) if slot.name == name)


def test_a_fixed_field_is_resolved_from_the_schema() -> None:
    assert _slot("scheme.code").state == Resolved("PM-KISAN")


def test_a_farmer_field_starts_missing() -> None:
    assert _slot("enrolmentId").state == Missing()


def test_each_slot_keeps_its_field_in_the_schemas_order() -> None:
    slots = build_field_slots(_SCHEMA)

    assert [slot.name for slot in slots] == [
        "informationMode",
        "scheme.code",
        "enrolmentId",
        "grievance.category.code",
        "grievance.description",
        "challenge.response.method",
    ]
    assert _slot("enrolmentId").field.pattern == "^[A-Za-z0-9]+$"


def test_the_otp_is_not_a_slot_until_init_has_run() -> None:
    names = {slot.name for slot in build_field_slots(_SCHEMA)}

    assert "challenge.response.value" not in names
