"""Tier 1 — an ask as the session keeps it: the ask, and each form field's
value and whether it was asked."""

from __future__ import annotations

from dataclasses import replace

from dss.core.forms.models import ActionField, FieldSource
from dss.core.intent.models import (
    Ask,
    GuessedScheme,
    InteractionType,
    OpenAskStatus,
    OpenAskUpdate,
    ReadValue,
    Scheme,
    SubjectCategory,
)
from dss.core.settlement.ask_state import (
    AskStatus,
    InputState,
    StoredAsk,
    StoredField,
    brief_open_asks,
    join_open_asks,
    reveal_values,
    store_ask,
)
from dss.core.settlement.field_slots import build_field_slots
from dss.core.settlement.models import Resolved, Slot
from dss.core.redaction.visibility import Visibility
from dss.core.shared.models import ProviderAction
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


def test_a_farmer_field_starts_not_yet_asked_and_others_are_not_needed() -> None:
    stored = store_ask(_COMPLAINT, _FIELDS, is_settled=False)

    assert _stored(stored, "enrolmentId").input_state is InputState.PENDING
    assert _stored(stored, "provider.id").input_state is InputState.NOT_NEEDED
    assert _stored(stored, "scheme.code").input_state is InputState.NOT_NEEDED


def test_the_session_keeps_its_asks_through_json() -> None:
    state = SessionState(
        asks=(
            store_ask(_COMPLAINT, _with_value("enrolmentId", "PMK1"), is_settled=False),
        )
    )

    assert SessionState.model_validate_json(state.model_dump_json()) == state


def test_an_ask_saved_waiting_on_its_fields_is_open() -> None:
    stored = store_ask(_COMPLAINT, _FIELDS, is_settled=False)

    assert stored.status is AskStatus.OPEN


def test_a_settled_ask_or_one_with_no_form_is_not_open() -> None:
    """Only a form journey is picked up again; any other ask is read again
    from the history, as before."""

    settled = store_ask(_COMPLAINT, _FIELDS, is_settled=True)
    assert settled.status is AskStatus.SETTLED
    place = Slot("place", Resolved("Pune"))
    no_form = store_ask(_COMPLAINT, (place,), is_settled=False)
    assert no_form.status is AskStatus.SETTLED


_PM_KISAN = Scheme(code="PM-KISAN", name="PM Kisan Samman Nidhi")


def _kisan_complaint(ask_id: int, *, scheme: Scheme = _PM_KISAN) -> Ask:
    return an_ask(
        id=ask_id,
        subject_categories=SubjectCategory.GRIEVANCE,
        interaction_type=InteractionType.ACT,
        action=ProviderAction.SUPPORT,
        scheme=scheme,
    )


def _open(ask: Ask, **values: str) -> StoredAsk:
    return StoredAsk(
        ask=ask,
        fields=tuple(
            StoredField(name=name, value=value) for name, value in values.items()
        ),
        status=AskStatus.OPEN,
    )


_RAIN = an_ask(
    id=0,
    subject_categories=SubjectCategory.WEATHER,
    interaction_type=InteractionType.OBSERVE,
)


def test_a_new_ask_like_an_open_one_goes_on_with_its_values() -> None:
    again = _kisan_complaint(0)

    joined = join_open_asks((again,), (_open(_kisan_complaint(3), enrolmentId="PMK1"),))

    assert joined.asks == (again.model_copy(update={"id": 3}),)
    assert joined.values_by_ask == {3: {"enrolmentId": "PMK1"}}


def test_an_open_ask_waits_while_the_farmer_asks_something_else() -> None:
    """Asking for the complaint's fields on every other question would nag."""

    waiting = _open(_kisan_complaint(0))

    joined = join_open_asks((_RAIN,), (waiting,))

    assert [ask.subject_category for ask in joined.asks] == ["Weather"]
    assert joined.open_asks == (waiting,)


def test_a_message_with_no_ask_of_its_own_goes_on_with_the_open_ask() -> None:
    """A bare reply ("PMK1234", "hello") names nothing new."""

    joined = join_open_asks((), (_open(_kisan_complaint(5), enrolmentId="PMK1"),))

    assert [(ask.id, ask.scheme) for ask in joined.asks] == [(5, _PM_KISAN)]
    assert joined.values_by_ask == {5: {"enrolmentId": "PMK1"}}
    assert joined.open_asks == ()


def test_a_question_about_the_scheme_is_not_the_complaint() -> None:
    """ "Full form of PM-KISAN" names the scheme, but wants an answer."""

    question = an_ask(
        id=0,
        subject_categories=SubjectCategory.GRIEVANCE,
        interaction_type=InteractionType.ADVISE,
        scheme=_PM_KISAN,
    )

    joined = join_open_asks((question,), (_open(_kisan_complaint(0)),))

    assert [ask.interaction_type for ask in joined.asks] == [InteractionType.ADVISE]
    assert len(joined.open_asks) == 1


def test_a_guessed_scheme_is_the_same_scheme() -> None:
    guessed = _kisan_complaint(0).model_copy(
        update={"scheme": GuessedScheme(scheme=_PM_KISAN)}
    )

    joined = join_open_asks((guessed,), (_open(_kisan_complaint(0)),))

    assert joined.open_asks == ()


def test_an_ask_that_is_not_open_does_not_join() -> None:
    closed = StoredAsk(ask=_kisan_complaint(0), status=AskStatus.SETTLED)

    assert join_open_asks((), (closed,)).asks == ()


def test_another_scheme_is_another_ask() -> None:
    pmfby = Scheme(code="PMFBY", name="Fasal Bima")

    joined = join_open_asks(
        (_kisan_complaint(0, scheme=pmfby),), (_open(_kisan_complaint(0)),)
    )

    assert [ask.scheme for ask in joined.asks] == [pmfby]
    assert len(joined.open_asks) == 1


def _update(ask_id: int, status: OpenAskStatus) -> OpenAskUpdate:
    return OpenAskUpdate(ask_id=ask_id, status=status)


def test_intent_says_an_open_ask_goes_on_beside_a_new_question() -> None:
    """ "PMK1234, and will it rain?" """

    joined = join_open_asks(
        (_RAIN,),
        (_open(_kisan_complaint(0)),),
        updates=(_update(0, OpenAskStatus.CONTINUES),),
    )

    assert [(ask.id, ask.subject_category) for ask in joined.asks] == [
        (1, "Weather"),
        (0, "Grievance"),
    ]


def test_intent_says_an_open_ask_waits_on_a_message_with_no_ask() -> None:
    """ "ok thanks" names nothing, but it is no reply either."""

    waiting = _open(_kisan_complaint(0))

    joined = join_open_asks((), (waiting,), updates=(_update(0, OpenAskStatus.WAITS),))

    assert joined.asks == ()
    assert joined.open_asks == (waiting,)


def test_a_dropped_ask_is_closed_as_dropped() -> None:
    joined = join_open_asks(
        (), (_open(_kisan_complaint(0)),), updates=(_update(0, OpenAskStatus.DROPPED),)
    )

    (closed,) = joined.dropped
    assert joined.asks == () and joined.open_asks == ()
    assert closed.status is AskStatus.DROPPED


def test_an_update_for_an_ask_not_open_is_ignored() -> None:
    joined = join_open_asks(
        (), (_open(_kisan_complaint(0)),), updates=(_update(7, OpenAskStatus.DROPPED),)
    )

    assert len(joined.asks) == 1


def test_intent_is_told_each_open_ask_by_id_and_fields_never_values() -> None:
    stored = store_ask(
        _kisan_complaint(4),
        _with_value("enrolmentId", "PMK1234567"),
        is_settled=False,
        asked=("grievance.description",),
    )

    (brief,) = brief_open_asks((stored,))

    assert (brief.ask_id, brief.category, brief.scheme, brief.action) == (
        4,
        "Grievance",
        "PM-KISAN",
        "support",
    )
    fields = {field.name: field for field in brief.fields}
    assert list(fields) == [
        "enrolmentId",
        "grievance.category.code",
        "grievance.description",
    ]
    assert fields["enrolmentId"].is_given
    assert fields["grievance.description"].is_asked
    assert fields["grievance.category.code"].choices[:2] == ("G001", "G002")
    assert "PMK1234567" not in brief.model_dump_json()


def test_a_new_ask_gets_an_id_no_ask_in_the_session_has() -> None:
    """Ids stay the same for the whole session, so intent can name an open
    ask by its id on any later turn."""

    answered = StoredAsk(ask=_kisan_complaint(4), status=AskStatus.FULFILLED)

    joined = join_open_asks((_RAIN,), (answered, _open(_kisan_complaint(2))))

    assert [ask.id for ask in joined.asks] == [5]


def test_intent_values_join_a_continuing_asks_stored_ones() -> None:
    stored = _open(_kisan_complaint(2), **{"grievance.category.code": "G001"})
    update = OpenAskUpdate(
        ask_id=2,
        status=OpenAskStatus.CONTINUES,
        values=(ReadValue(field="enrolmentId", value="UP123456789"),),
    )

    joined = join_open_asks((), (stored,), updates=(update,))

    assert joined.values_by_ask == {
        2: {"grievance.category.code": "G001", "enrolmentId": "UP123456789"}
    }


def test_intent_values_reach_an_open_ask_the_message_named_again() -> None:
    """ "My PM-KISAN complaint, ID UP123456789": a new ask that is ask 2."""

    update = OpenAskUpdate(
        ask_id=2,
        status=OpenAskStatus.CONTINUES,
        values=(ReadValue(field="enrolmentId", value="UP123456789"),),
    )

    joined = join_open_asks(
        (_kisan_complaint(0),), (_open(_kisan_complaint(2)),), updates=(update,)
    )

    assert joined.values_by_ask == {2: {"enrolmentId": "UP123456789"}}


def test_a_tagged_value_is_swapped_back_for_the_real_one() -> None:
    visibility = Visibility(values={"«pm_kisan_id_1»": "UP123456789"})
    update = OpenAskUpdate(
        ask_id=2,
        status=OpenAskStatus.CONTINUES,
        values=(ReadValue(field="enrolmentId", value="«pm_kisan_id_1»"),),
    )

    (revealed,) = reveal_values((update,), visibility)

    assert revealed.values == (ReadValue(field="enrolmentId", value="UP123456789"),)


def test_a_value_that_cannot_be_swapped_back_is_left_out() -> None:
    """A destroyed Aadhaar stays a tag: never stored, so it is asked again."""

    update = OpenAskUpdate(
        ask_id=2,
        status=OpenAskStatus.CONTINUES,
        values=(ReadValue(field="enrolmentId", value="«aadhaar_1»"),),
    )

    (revealed,) = reveal_values((update,), Visibility(values={}))

    assert revealed.values == ()
