"""An ask as the session keeps it between turns (#263). Only what the ask
itself does not hold: each form field's value and whether it was asked.
Action, scheme and place are read again from the stored ask."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from dss.core.forms.models import FieldSource, JsonScalar
from dss.core.intent.models import (
    Ask,
    AskId,
    GuessedScheme,
    Scheme,
    UnlistedScheme,
)
from dss.core.settlement.models import Resolved, Slot


class InputState(StrEnum):
    PENDING = "pending"  # needed, not asked yet
    ASKED = "asked"  # the question went out; we wait for it
    NOT_NEEDED = "not_needed"  # not the farmer's to give


class Answered(StrEnum):
    FULFILLED = "fulfilled"
    UNFULFILLED = "unfulfilled"
    ERRORED = "errored"


class StoredField(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    # None until we have one. Never the OTP's: it is used and dropped.
    value: JsonScalar | None = None
    input_state: InputState = InputState.PENDING


class StoredAsk(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ask: Ask
    fields: tuple[StoredField, ...] = ()
    # A form journey still waiting on the farmer: picked up again next turn.
    is_open: bool = False
    # None until the provider has answered.
    answered: Answered | None = None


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
    return StoredAsk(ask=ask, fields=fields, is_open=bool(fields) and not is_settled)


def _store_field(slot: Slot, *, is_asked: bool) -> StoredField:
    return StoredField(
        name=slot.name,
        value=_kept_value(slot),
        input_state=InputState.ASKED if is_asked else InputState.PENDING,
    )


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


def join_open_asks(new_asks: Sequence[Ask], stored: Sequence[StoredAsk]) -> JoinedAsks:
    """A new ask that is an open one goes on with its stored values. With no
    ask of its own, the message (a bare reply, "hello") goes on with every
    open ask. Otherwise the open asks wait: asking for their fields beside an
    unrelated question would nag."""

    stored_open = [ask for ask in stored if ask.is_open]
    if not new_asks:
        return _go_on_with(stored_open)
    matches = {ask.id: _find_same(ask, stored_open) for ask in new_asks}
    named = [match for match in matches.values() if match is not None]
    return JoinedAsks(
        asks=tuple(new_asks),
        values_by_ask={
            ask_id: _values_of(match)
            for ask_id, match in matches.items()
            if match is not None
        },
        open_asks=tuple(ask for ask in stored_open if ask not in named),
    )


def _go_on_with(stored_open: Sequence[StoredAsk]) -> JoinedAsks:
    asks = tuple(
        open_ask.ask.model_copy(update={"id": AskId(position)})
        for position, open_ask in enumerate(stored_open)
    )
    return JoinedAsks(
        asks=asks,
        values_by_ask={
            ask.id: _values_of(open_ask)
            for ask, open_ask in zip(asks, stored_open, strict=True)
        },
        open_asks=(),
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


def _values_of(stored: StoredAsk) -> Mapping[str, JsonScalar]:
    return {
        field.name: field.value for field in stored.fields if field.value is not None
    }
