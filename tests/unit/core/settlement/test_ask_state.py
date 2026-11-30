"""Tier 1 — an ask as the session keeps it: the ask, and each form field's
value and whether it was asked."""

from __future__ import annotations

from dataclasses import replace

from dss.core.forms.models import ActionField, FieldSource
from dss.core.intent.models import InteractionType, SubjectCategory
from dss.core.settlement.ask_state import (
    InputState,
    StoredAsk,
    StoredField,
    store_ask,
)
from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import Resolved, Slot
from dss.core.shared.session_state import SessionState
from tests.support.asks import an_ask
from tests.support.grievance_pack import PMKISAN_SUPPORT, find_action_schema
from tests.support.providers import build_capability

_COMPLAINT = an_ask(
    subject_categories=SubjectCategory.GRIEVANCE,
    interaction_type=InteractionType.ACT,
)
_FIELDS = build_field_slots(
    find_action_schema(PMKISAN_SUPPORT),
    provider=build_capability(provider_id="kisan-desk"),
)


def _with_value(name: str, value: str) -> tuple[Slot, ...]:
    return tuple(
        replace(slot, state=Resolved(value)) if slot.name == name else slot
        for slot in _FIELDS
    )


def _stored(stored: StoredAsk, name: str) -> StoredField:
    return next(field for field in stored.fields if field.name == name)


def test_a_fields_value_is_kept_once_we_have_it() -> None:
    stored = store_ask(
        _COMPLAINT, _with_value("enrolmentId", "PMK1234567"), is_settled=False
    )

    assert _stored(stored, "enrolmentId").value == "PMK1234567"
    assert _stored(stored, "provider.id").value == "kisan-desk"
    assert _stored(stored, "grievance.description").value is None


def test_a_slot_intent_reads_is_not_kept_its_ask_is() -> None:
    """Action, scheme and place are read again from the stored ask."""

    stored = store_ask(
        _COMPLAINT, (Slot("place", Resolved("Pune")), *_FIELDS), is_settled=False
    )

    assert "place" not in {field.name for field in stored.fields}
    assert stored.ask == _COMPLAINT


def test_the_otps_value_is_never_kept() -> None:
    otp = Slot(
        "challenge.response.value",
        Resolved("4821"),
        field=ActionField(path="challenge.response.value", source=FieldSource.INIT),
    )

    stored = store_ask(_COMPLAINT, (*_FIELDS, otp), is_settled=False)

    assert _stored(stored, "challenge.response.value").value is None


def test_a_field_starts_not_yet_asked() -> None:
    stored = store_ask(_COMPLAINT, _FIELDS, is_settled=False)

    assert _stored(stored, "enrolmentId").input_state is InputState.PENDING


def test_the_session_keeps_its_asks_through_json() -> None:
    state = SessionState(
        asks=(
            store_ask(_COMPLAINT, _with_value("enrolmentId", "PMK1"), is_settled=False),
        )
    )

    assert SessionState.model_validate_json(state.model_dump_json()) == state


def test_an_ask_saved_waiting_on_its_fields_is_open() -> None:
    assert store_ask(_COMPLAINT, _FIELDS, is_settled=False).is_open


def test_a_settled_ask_or_one_with_no_form_is_not_open() -> None:
    """Only a form journey is picked up again; any other ask is read again
    from the history, as before."""

    assert not store_ask(_COMPLAINT, _FIELDS, is_settled=True).is_open
    place = Slot("place", Resolved("Pune"))
    assert not store_ask(_COMPLAINT, (place,), is_settled=False).is_open
