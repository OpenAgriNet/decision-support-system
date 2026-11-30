"""Tier 1 — the order a farmer is asked for a form's fields: what init does
not need, then what init needs, then nothing (init or filing comes next)."""

from __future__ import annotations

from dataclasses import replace

from dss.core.forms.models import FormContext
from dss.core.settlement.asking_order import fields_init_needs, find_next_slots_to_ask
from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import Resolved, Slot
from tests.support.grievance_pack import (
    PMFBY_SUPPORT,
    PMKISAN_INIT,
    PMKISAN_SUPPORT,
    find_action_schema,
)
from tests.support.providers import build_capability

_DESK = build_capability()
_PMKISAN_INIT_NEEDS = fields_init_needs(find_action_schema(PMKISAN_INIT))


def _slots(context: FormContext, **given: str) -> tuple[Slot, ...]:
    return tuple(
        replace(slot, state=Resolved(given[slot.name])) if slot.name in given else slot
        for slot in build_field_slots(find_action_schema(context), provider=_DESK)
    )


def _names(slots: tuple[Slot, ...]) -> list[str]:
    return [slot.name for slot in slots]


def test_what_init_does_not_need_is_asked_first() -> None:
    asked = find_next_slots_to_ask(
        _slots(PMKISAN_SUPPORT), fields_init_needs=_PMKISAN_INIT_NEEDS
    )

    assert _names(asked) == ["grievance.category.code", "grievance.description"]


def test_what_init_needs_is_asked_once_the_rest_is_in() -> None:
    slots = _slots(
        PMKISAN_SUPPORT,
        **{"grievance.category.code": "G001", "grievance.description": "no money"},
    )

    asked = find_next_slots_to_ask(slots, fields_init_needs=_PMKISAN_INIT_NEEDS)

    assert _names(asked) == ["enrolmentId"]


def test_a_field_already_given_is_not_asked() -> None:
    slots = _slots(PMKISAN_SUPPORT, **{"grievance.description": "no money"})

    asked = find_next_slots_to_ask(slots, fields_init_needs=_PMKISAN_INIT_NEEDS)

    assert _names(asked) == ["grievance.category.code"]


def test_nothing_is_asked_once_every_field_is_in() -> None:
    slots = _slots(
        PMKISAN_SUPPORT,
        **{
            "grievance.category.code": "G001",
            "grievance.description": "no money",
            "enrolmentId": "PMK1234567",
        },
    )

    assert find_next_slots_to_ask(slots, fields_init_needs=_PMKISAN_INIT_NEEDS) == ()


def test_a_scheme_with_no_init_asks_every_farmer_field_at_once() -> None:
    asked = find_next_slots_to_ask(_slots(PMFBY_SUPPORT), fields_init_needs=frozenset())

    assert _names(asked) == [
        "enrolmentId",
        "applicantMobile",
        "cropYear",
        "season",
        "grievance.description",
    ]


def test_no_init_schema_means_init_needs_nothing() -> None:
    assert fields_init_needs(None) == frozenset()


def test_init_needing_a_field_the_form_does_not_have_asks_the_rest() -> None:
    """A pack may rename a field on one side only. Nothing is named in code,
    so the rest is still asked, and nothing fails."""

    asked = find_next_slots_to_ask(
        _slots(PMKISAN_SUPPORT), fields_init_needs=frozenset({"id"})
    )

    assert _names(asked) == [
        "enrolmentId",
        "grievance.category.code",
        "grievance.description",
    ]
