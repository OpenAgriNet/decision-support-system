"""Tier 1 — settling an ask from its frame."""

from __future__ import annotations

from dss.core.forms.models import FormContext
from dss.core.intent.models import (
    Ask,
    InteractionType,
    Scheme,
    SubjectCategory,
    UnclearAction,
)
from dss.core.settlement.ask_slots import frame_for
from dss.core.settlement.asking_order import fields_init_needs
from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import (
    Ambiguous,
    AskRequirements,
    AskSlot,
    CannotServe,
    Frame,
    Missing,
    NeedsClarification,
    Resolved,
    Settled,
    Slot,
    Unresolved,
    UnresolvedReason,
    Unservable,
    UnservableReason,
)
from dss.core.settlement.requirements import build_ask_requirements
from dss.core.settlement.service import settle
from tests.support.asks import an_ask, numbered
from tests.support.grievance_pack import (
    PMKISAN_INIT,
    PMKISAN_SUPPORT,
    find_action_schema,
)
from tests.support.providers import build_capability

PLACE = AskSlot.PLACE
# Form field names: settle works on any frame, not only an ask's.
PHONE = "phone"
VILLAGE = "village"


def test_no_slots_is_settled() -> None:
    frame = Frame(slots=())

    assert settle(frame) == Settled(frame)


def test_missing_slot_needs_clarification() -> None:
    place = Slot(name=PLACE, state=Missing())

    assert settle(Frame(slots=(place,))) == NeedsClarification(open_slots=(place,))


def test_ambiguous_slot_needs_clarification() -> None:
    choices = ("Aurangabad MH", "Aurangabad BR")
    place = Slot(name=PLACE, state=Ambiguous("Aurangabad", choices))

    assert settle(Frame(slots=(place,))) == NeedsClarification(open_slots=(place,))


def test_unresolved_slot_needs_clarification() -> None:
    place = Slot(
        name=PLACE, state=Unresolved(value="Xyzzy", reason=UnresolvedReason.NOT_FOUND)
    )

    assert settle(Frame(slots=(place,))) == NeedsClarification(open_slots=(place,))


def test_resolved_slots_are_settled() -> None:
    frame = Frame(slots=(Slot(name=PLACE, state=Resolved("Pune")),))

    assert settle(frame) == Settled(frame)


def test_open_slots_keep_frame_order() -> None:
    phone = Slot(name=PHONE, state=Missing())
    village = Slot(name=VILLAGE, state=Resolved("Wagholi"))
    place = Slot(name=PLACE, state=Missing())

    assert settle(Frame(slots=(phone, village, place))) == NeedsClarification(
        open_slots=(phone, place)
    )


def test_unservable_slot_beats_open_ones() -> None:
    """Asking first would make the farmer answer for nothing."""

    phone = Slot(name=PHONE, state=Missing())
    village = Slot(name=VILLAGE, state=Unservable("Rampur", UnservableReason.NO_FORM))

    assert settle(Frame(slots=(phone, village))) == CannotServe(slot=village)


def _ask(category: SubjectCategory, interaction: InteractionType) -> Ask:
    return an_ask(subject_categories=category, interaction_type=interaction)


def test_each_ask_settles_on_its_own() -> None:
    """Weather needs a place and none was given; a grievance needs none."""

    weather, grievance = numbered(
        _ask(SubjectCategory.WEATHER, InteractionType.OBSERVE),
        _ask(SubjectCategory.GRIEVANCE, InteractionType.ACT),
    )

    def requirements_for(ask: Ask) -> AskRequirements:
        return AskRequirements(
            needs_place=ask is weather,
            scheme_codes_with_a_form=frozenset(),
            actions_with_a_form=frozenset(),
        )

    assert settle(frame_for(weather, requirements_for(weather))) == (
        NeedsClarification(open_slots=(Slot(PLACE, Missing()),))
    )
    assert settle(frame_for(grievance, requirements_for(grievance))) == Settled(
        Frame(slots=())
    )


def test_a_scheme_is_not_turned_away_before_the_action_is_known() -> None:
    """PM-KISAN has a status form. If the farmer wants to check a complaint,
    we can serve it, so they are asked first."""

    pm_kisan = Scheme(code="PM-KISAN", name="PM Kisan Samman Nidhi")
    problem = an_ask(
        subject_categories=SubjectCategory.GRIEVANCE,
        interaction_type=InteractionType.ACT,
        action=UnclearAction.UNCLEAR,
        scheme=pm_kisan,
    )
    forms = [
        FormContext(scheme="PMFBY", category="Grievance", action="support"),
        FormContext(scheme="PM-KISAN", category="Grievance", action="status"),
    ]

    requirements = build_ask_requirements(problem, needs_place=False, forms=forms)

    assert settle(frame_for(problem, requirements)) == NeedsClarification(
        open_slots=(Slot(AskSlot.ACTION, Missing()),)
    )


_KISAN_FIELDS = build_field_slots(
    find_action_schema(PMKISAN_SUPPORT), provider=build_capability()
)
_KISAN_INIT_NEEDS = fields_init_needs(find_action_schema(PMKISAN_INIT))


def _named(*names: str) -> tuple[Slot, ...]:
    return tuple(slot for slot in _KISAN_FIELDS if slot.name in names)


def test_a_form_asks_its_next_group_of_fields() -> None:
    settlement = settle(Frame(slots=_KISAN_FIELDS), fields_init_needs=_KISAN_INIT_NEEDS)

    assert settlement == NeedsClarification(
        open_slots=_named("grievance.category.code", "grievance.description")
    )


def test_an_open_slot_intent_reads_is_asked_before_any_field() -> None:
    action = Slot(AskSlot.ACTION, Missing())

    settlement = settle(
        Frame(slots=(action, *_KISAN_FIELDS)), fields_init_needs=_KISAN_INIT_NEEDS
    )

    assert settlement == NeedsClarification(open_slots=(action,))
