"""Keeps a turn's personal values out of every telemetry sink.

Only the turn knows them, and spans and log lines leave from anywhere: a
generator's finalizer, an export thread. So the turn holds its values here and
each sink conceals what it exports on the way out. Stdlib only: a sink may not
import the core, so the values come in behind ``Concealer``.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol, Self

# What a sink exports in place of a value it could not safely conceal.
WITHHELD_IN_TELEMETRY = "«withheld»"


class Concealer(Protocol):
    def conceal_body(self, body: Any) -> Any: ...

    def merged_with(self, other: Self) -> Self: ...


@dataclass
class TurnConcealment:
    """Mutable on purpose: a streamed turn holds values in a child task, and
    only a shared object carries them to the request and the sinks around it."""

    _concealer: Concealer | None = field(default=None, init=False)
    # A form's raw values until masking gives them tags. Kept for the whole
    # turn if the form never masks: a form with errors still holds them.
    _provisional: Concealer | None = field(default=None, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def hold(self, concealer: Concealer) -> None:
        with self._lock:
            self._concealer = (
                concealer
                if self._concealer is None
                else self._concealer.merged_with(concealer)
            )

    def hold_provisionally(self, concealer: Concealer) -> None:
        with self._lock:
            self._provisional = concealer

    def forget(self) -> None:
        with self._lock:
            self._concealer = None
            self._provisional = None

    def release_provisional(self) -> None:
        with self._lock:
            self._provisional = None

    def conceal(self, value: Any) -> Any:
        try:
            for concealer in (self._concealer, self._provisional):
                if concealer is not None:
                    value = concealer.conceal_body(value)
        except Exception:  # noqa: BLE001 — a sink must never export the raw value
            return _withheld_in_shape_of(value)
        return value


_current: ContextVar[TurnConcealment | None] = ContextVar(
    "dss_turn_concealment", default=None
)


def watch_turn_concealment() -> TurnConcealment:
    """Start holding the values of the turn this context will run."""

    concealment = TurnConcealment()
    _current.set(concealment)
    return concealment


def ensure_turn_concealment() -> TurnConcealment:
    return _current.get() or watch_turn_concealment()


@contextmanager
def turn_concealment() -> Iterator[TurnConcealment]:
    """The current holder, or one for this turn alone when there is none.

    Ended by forgetting it, not by resetting the variable: a streamed turn can
    finish in another context, where a reset would fail."""

    current = _current.get()
    if current is not None:
        yield current
        return
    owned = watch_turn_concealment()
    try:
        yield owned
    finally:
        owned.forget()
        if _current.get() is owned:
            _current.set(None)


def current_turn_concealment() -> TurnConcealment | None:
    return _current.get()


def hold_for_telemetry(concealer: Concealer) -> None:
    ensure_turn_concealment().hold(concealer)


def hold_provisionally(concealer: Concealer) -> None:
    ensure_turn_concealment().hold_provisionally(concealer)


def release_provisional_hold() -> None:
    ensure_turn_concealment().release_provisional()


def conceal_for_telemetry(
    value: Any, *, concealment: TurnConcealment | None = None
) -> Any:
    """``value`` with the turn's held values hidden. Outside a turn there are
    none, so it passes as it is."""

    holder = concealment or _current.get()
    return value if holder is None else holder.conceal(value)


def _withheld_in_shape_of(value: Any) -> Any:
    # Keeps the keys, so span attributes stay a mapping an exporter can send.
    if isinstance(value, dict):
        return dict.fromkeys(value, WITHHELD_IN_TELEMETRY)
    return WITHHELD_IN_TELEMETRY
