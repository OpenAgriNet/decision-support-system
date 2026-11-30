"""An ask as the session keeps it between turns (#263). Only what the ask
itself does not hold: each form field's value and whether it was asked.
Action, scheme and place are read again from the stored ask."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from dss.core.forms.models import FieldSource, JsonScalar
from dss.core.intent.models import Ask, AskId, Scheme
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
    """The turn's asks, with the open ones from the session among them, ids
    unique in the turn."""

    asks: tuple[Ask, ...]
    # The values each ask already has for its form fields, by turn id.
    values_by_ask: Mapping[AskId, Mapping[str, JsonScalar]]


def join_open_asks(new_asks: Sequence[Ask], stored: Sequence[StoredAsk]) -> JoinedAsks:
    """A new ask like an open one is that ask: it keeps the new reading and
    goes on with the stored values. An open ask the turn does not name joins
    after the new ones."""

    unmatched = [ask for ask in stored if ask.is_open]
    values_by_ask: dict[AskId, Mapping[str, JsonScalar]] = {}
    for ask in new_asks:
        match = next(
            (open_ask for open_ask in unmatched if _is_same(ask, open_ask.ask)), None
        )
        if match is not None:
            unmatched.remove(match)
            values_by_ask[ask.id] = _values_of(match)
    rejoined = tuple(
        open_ask.ask.model_copy(update={"id": AskId(len(new_asks) + position)})
        for position, open_ask in enumerate(unmatched)
    )
    for ask, open_ask in zip(rejoined, unmatched, strict=True):
        values_by_ask[ask.id] = _values_of(open_ask)
    return JoinedAsks(asks=(*new_asks, *rejoined), values_by_ask=values_by_ask)


def _is_same(new: Ask, stored: Ask) -> bool:
    return _identity(new) == _identity(stored)


def _identity(ask: Ask) -> tuple[str, str | None, str | None]:
    scheme = ask.scheme.code if isinstance(ask.scheme, Scheme) else None
    return (ask.subject_category, scheme, ask.known_action)


def _values_of(stored: StoredAsk) -> Mapping[str, JsonScalar]:
    return {
        field.name: field.value for field in stored.fields if field.value is not None
    }
