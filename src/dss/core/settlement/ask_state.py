"""An ask as the session keeps it between turns (#263). Only what the ask
itself does not hold: each form field's value and whether it was asked.
Action, scheme and place are read again from the stored ask."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from dss.core.forms.models import FieldSource, JsonScalar, label_of
from dss.core.intent.models import (
    Ask,
    AskId,
    GuessedScheme,
    OpenAskBrief,
    OpenAskStatus,
    OpenAskUpdate,
    OpenFieldBrief,
    ReadValue,
    Scheme,
    UnlistedScheme,
)
from dss.core.redaction.visibility import TAG, Visibility
from dss.core.settlement.models import Resolved, Slot


class InputState(StrEnum):
    PENDING = "pending"  # needed, not asked yet
    ASKED = "asked"  # the question went out; we wait for it
    NOT_NEEDED = "not_needed"  # not the farmer's to give


class AskStatus(StrEnum):
    """Where an ask is. One field, so no stored ask can be open and answered
    at once."""

    OPEN = "open"  # a form journey waiting on the farmer
    SETTLED = "settled"  # nothing missing; the provider has not answered yet
    FULFILLED = "fulfilled"
    UNFULFILLED = "unfulfilled"
    ERRORED = "errored"
    DROPPED = "dropped"  # the farmer gave it up


class StoredField(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    # Kept: the OTP's says what it is, and its name does not.
    label: str
    # None until we have one. Never the OTP's: it is used and dropped.
    value: JsonScalar | None = None
    input_state: InputState = InputState.PENDING
    # The pack's allowed values, so intent can map "paisa nahi aaya" to one.
    choices: tuple[str, ...] = ()


class StoredAsk(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ask: Ask
    fields: tuple[StoredField, ...] = ()
    status: AskStatus = AskStatus.SETTLED


def store_ask(
    ask: Ask,
    slots: Sequence[Slot],
    *,
    is_settled: bool,
    asked: Collection[str] = (),
) -> StoredAsk:
    """`asked`: the fields asked this turn."""

    fields = tuple(
        _store_field(slot, is_asked=slot.name in asked)
        for slot in slots
        if slot.field is not None
    )
    is_open = bool(fields) and not is_settled
    return StoredAsk(
        ask=ask,
        fields=fields,
        status=AskStatus.OPEN if is_open else AskStatus.SETTLED,
    )


def _store_field(slot: Slot, *, is_asked: bool) -> StoredField:
    return StoredField(
        name=slot.name,
        label=label_of(slot.field),
        value=_kept_value(slot),
        input_state=_input_state_of(slot, is_asked=is_asked),
        choices=tuple(str(choice) for choice in slot.field.allowed_values)
        if slot.field is not None
        else (),
    )


# Filled from the schema or discovery, never asked.
_NOT_THE_FARMERS = frozenset({FieldSource.FIXED, FieldSource.PROVIDER})


def _input_state_of(slot: Slot, *, is_asked: bool) -> InputState:
    if slot.field is not None and slot.field.source in _NOT_THE_FARMERS:
        return InputState.NOT_NEEDED
    return InputState.ASKED if is_asked else InputState.PENDING


def _kept_value(slot: Slot) -> JsonScalar | None:
    if slot.field is None or slot.field.source is FieldSource.INIT:
        return None
    match slot.state:
        case Resolved(value=value):
            return value
        case _:
            return None


@dataclass(frozen=True)
class JoinedAsks:
    """The turn's asks, with the open ones intent says go on among them."""

    asks: tuple[Ask, ...]
    # The values each ask already has for its form fields, by its id.
    values_by_ask: Mapping[AskId, Mapping[str, JsonScalar]]
    # Open asks intent says wait, or says nothing of. Kept as they are.
    open_asks: tuple[StoredAsk, ...]
    # Open asks the farmer gave up, closed as dropped.
    dropped: tuple[StoredAsk, ...]


def apply_open_ask_updates(
    new_asks: Sequence[Ask],
    session_asks: Sequence[StoredAsk],
    *,
    updates: Sequence[OpenAskUpdate] = (),
) -> JoinedAsks:
    """Intent decides what the message means for each open ask (`updates`, by
    the ask's id); this only looks each one up and applies it. One that
    continues joins the turn with its stored values and this turn's on top.
    One intent says nothing of waits."""

    status_by_id = {update.ask_id: update.status for update in updates}
    values_by_id = {update.ask_id: update.values for update in updates}
    open_asks = [ask for ask in session_asks if ask.status is AskStatus.OPEN]

    def with_status(status: OpenAskStatus) -> list[StoredAsk]:
        return [
            open_ask
            for open_ask in open_asks
            if status_by_id.get(open_ask.ask.id, OpenAskStatus.WAITS) is status
        ]

    going_on = with_status(OpenAskStatus.CONTINUES)
    return JoinedAsks(
        asks=(
            *_with_session_ids(new_asks, session_asks=session_asks),
            *(open_ask.ask for open_ask in going_on),
        ),
        values_by_ask={
            open_ask.ask.id: {
                **_values_of(open_ask),
                **{read.field: read.value for read in values_by_id[open_ask.ask.id]},
            }
            for open_ask in going_on
        },
        open_asks=tuple(with_status(OpenAskStatus.WAITS)),
        dropped=tuple(
            open_ask.model_copy(update={"status": AskStatus.DROPPED})
            for open_ask in with_status(OpenAskStatus.DROPPED)
        ),
    )


def _with_session_ids(
    new_asks: Sequence[Ask], *, session_asks: Sequence[StoredAsk]
) -> tuple[Ask, ...]:
    """Ids hold for the whole session: a new ask takes the next id no stored
    ask has, so intent can name it on any later turn."""

    next_free = max((stored.ask.id for stored in session_asks), default=-1) + 1
    return tuple(
        ask.model_copy(update={"id": AskId(next_free + position)})
        for position, ask in enumerate(new_asks)
    )


def brief_open_asks(stored: Sequence[StoredAsk]) -> tuple[OpenAskBrief, ...]:
    """What intent is told of each open ask. Never a value the farmer gave."""

    return tuple(
        _brief(open_ask) for open_ask in stored if open_ask.status is AskStatus.OPEN
    )


def _brief(open_ask: StoredAsk) -> OpenAskBrief:
    ask = open_ask.ask
    return OpenAskBrief(
        ask_id=ask.id,
        category=ask.subject_category,
        scheme=_scheme_identity(ask.scheme),
        action=str(ask.action) if ask.action is not None else None,
        fields=tuple(
            OpenFieldBrief(
                name=field.name,
                label=field.label,
                is_given=field.value is not None,
                is_asked=field.input_state is InputState.ASKED,
                choices=field.choices,
            )
            for field in open_ask.fields
            if field.input_state is not InputState.NOT_NEEDED
        ),
    )


def _scheme_identity(
    scheme: Scheme | GuessedScheme | UnlistedScheme | None,
) -> str | None:
    match scheme:
        case Scheme(code=code) | GuessedScheme(scheme=Scheme(code=code)):
            return code
        case UnlistedScheme(name=name):
            return name
        case None:
            return None


def reveal_values(
    updates: Sequence[OpenAskUpdate], visibility: Visibility
) -> tuple[OpenAskUpdate, ...]:
    """Intent reads the redacted message, so a value may be a tag. Each is
    swapped for the real value; one that cannot be (a destroyed Aadhaar) is
    left out, never stored."""

    return tuple(
        update.model_copy(update={"values": _revealed(update.values, visibility)})
        for update in updates
    )


def _revealed(
    values: Sequence[ReadValue], visibility: Visibility
) -> tuple[ReadValue, ...]:
    revealed = (
        item.model_copy(update={"value": visibility.reveal(item.value)})
        for item in values
    )
    return tuple(item for item in revealed if not TAG.search(item.value))


def _values_of(stored: StoredAsk) -> Mapping[str, JsonScalar]:
    return {
        field.name: field.value for field in stored.fields if field.value is not None
    }
