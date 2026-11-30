"""An ask as the session keeps it between turns (#263). Only what the ask
itself does not hold: each form field's value and whether it was asked.
Action, scheme and place are read again from the stored ask."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from dss.core.forms.models import FieldSource, JsonScalar
from dss.core.intent.models import Ask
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
