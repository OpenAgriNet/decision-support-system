"""An ask as the session keeps it between turns (#263). Only what the ask
itself does not hold: each form field's value and whether it was asked.
Action, scheme and place are read again from the stored ask."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from dss.core.forms.models import FieldSource, JsonScalar, label_for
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
    """The turn's asks, with the open ones it picks up among them, ids unique
    in the turn."""

    asks: tuple[Ask, ...]
    # The values each ask already has for its form fields, by turn id.
    values_by_ask: Mapping[AskId, Mapping[str, JsonScalar]]
    # Open asks this turn leaves alone. Kept as they are, for a later turn.
    open_asks: tuple[StoredAsk, ...]
    # Open asks the farmer gave up, closed as dropped.
    dropped: tuple[StoredAsk, ...]


def join_open_asks(
    new_asks: Sequence[Ask],
    stored: Sequence[StoredAsk],
    *,
    updates: Sequence[OpenAskUpdate] = (),
) -> JoinedAsks:
    """`updates` are intent's, one per open ask, by the ask's id. A new ask
    that is an open one goes on with its stored values, whatever intent read.
    An open ask intent said nothing of goes on when the message names no ask
    of its own (a bare reply), and waits otherwise: asking for its fields
    beside an unrelated question would nag."""

    stored_open = [ask for ask in stored if ask.status is AskStatus.OPEN]
    matches = {ask.id: _find_same(ask, stored_open) for ask in new_asks}
    named = [match for match in matches.values() if match is not None]
    update_by_id = {update.ask_id: update for update in updates}
    status_by_id = {update.ask_id: update.status for update in updates}
    statuses = [
        _status_of(
            status_by_id.get(open_ask.ask.id),
            is_named=open_ask in named,
            has_new_asks=bool(new_asks),
        )
        for open_ask in stored_open
    ]
    with_status = list(zip(stored_open, statuses, strict=True))
    going_on = [
        open_ask
        for open_ask, status in with_status
        if status is OpenAskStatus.CONTINUES and open_ask not in named
    ]
    numbered = _with_session_ids(new_asks, matches, stored=stored)
    return JoinedAsks(
        asks=(*numbered, *(open_ask.ask for open_ask in going_on)),
        values_by_ask={
            **{
                ask.id: _values_with(match, update_by_id.get(match.ask.id))
                for ask, match in zip(numbered, matches.values(), strict=True)
                if match is not None
            },
            **{
                open_ask.ask.id: _values_with(
                    open_ask, update_by_id.get(open_ask.ask.id)
                )
                for open_ask in going_on
            },
        },
        open_asks=tuple(
            open_ask
            for open_ask, status in with_status
            if status is OpenAskStatus.WAITS
        ),
        dropped=tuple(
            _closed_as_dropped(open_ask)
            for open_ask, status in with_status
            if status is OpenAskStatus.DROPPED
        ),
    )


def _with_session_ids(
    new_asks: Sequence[Ask],
    matches: Mapping[AskId, StoredAsk | None],
    *,
    stored: Sequence[StoredAsk],
) -> tuple[Ask, ...]:
    """Ids hold for the whole session. A new ask that is an open one takes its
    id; any other takes the next id no stored ask has."""

    next_free = max((stored_ask.ask.id for stored_ask in stored), default=-1) + 1
    unmatched = [ask for ask in new_asks if matches[ask.id] is None]
    fresh_ids = {
        ask.id: AskId(next_free + position) for position, ask in enumerate(unmatched)
    }
    return tuple(
        ask.model_copy(update={"id": _session_id(ask, matches[ask.id], fresh_ids)})
        for ask in new_asks
    )


def _session_id(
    ask: Ask, match: StoredAsk | None, fresh_ids: Mapping[AskId, AskId]
) -> AskId:
    return match.ask.id if match is not None else fresh_ids[ask.id]


def _status_of(
    reading: OpenAskStatus | None, *, is_named: bool, has_new_asks: bool
) -> OpenAskStatus:
    if is_named:
        return OpenAskStatus.CONTINUES
    if reading is not None:
        return reading
    return OpenAskStatus.WAITS if has_new_asks else OpenAskStatus.CONTINUES


def _closed_as_dropped(open_ask: StoredAsk) -> StoredAsk:
    return open_ask.model_copy(update={"status": AskStatus.DROPPED})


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
                label=label_for(field.name),
                is_given=field.value is not None,
                is_asked=field.input_state is InputState.ASKED,
                choices=field.choices,
            )
            for field in open_ask.fields
            if field.input_state is not InputState.NOT_NEEDED
        ),
    )


def _find_same(ask: Ask, stored_open: Sequence[StoredAsk]) -> StoredAsk | None:
    return next(
        (
            open_ask
            for open_ask in stored_open
            if _identity(open_ask.ask) == _identity(ask)
        ),
        None,
    )


def _identity(ask: Ask) -> tuple[object, ...]:
    """Everything that says which request an ask is. Place and subject words
    are left out: a later turn may say them differently."""

    return (
        ask.subject_category,
        ask.interaction_type,
        _scheme_identity(ask.scheme),
        ask.action,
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


def _values_with(
    stored: StoredAsk, update: OpenAskUpdate | None
) -> Mapping[str, JsonScalar]:
    """The stored values, with what intent read this turn on top. Settlement
    checks each against its field's rules."""

    read = {} if update is None else {item.field: item.value for item in update.values}
    return {**_values_of(stored), **read}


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
