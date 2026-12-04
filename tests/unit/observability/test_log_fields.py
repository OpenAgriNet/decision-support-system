"""Every `dss` line carries the turn's ids as fields HyperDX can filter on."""

from __future__ import annotations

import logging
import sys
from contextvars import Context

import anyio
import pytest

from dss.core.redaction.visibility import Visibility
from dss.observability.concealment import hold_for_telemetry, watch_turn_concealment
from dss.observability.log_fields import (
    ConcealingFormatter,
    KeyValueFormatter,
    TurnFilter,
    bind_turn_ids,
    current_turn_ids,
    watch_request_turn_ids,
)


@pytest.fixture
def record() -> logging.LogRecord:
    return logging.LogRecord("dss.test", logging.INFO, __file__, 1, "hello", None, None)


def _bind_turn(transaction_id: str = "txn-1") -> None:
    bind_turn_ids(
        transaction_id=transaction_id,
        turn_message_id="msg-1",
        session_id="sess-1",
        sender_id="farmer-app",
    )


def test_a_line_outside_a_turn_leaves_its_ids_off(record):
    Context().run(TurnFilter().filter, record)

    assert not hasattr(record, "transaction_id")
    assert not hasattr(record, "sender_id")


def test_a_line_inside_a_turn_carries_its_ids(record):
    async def logged_inside_a_turn():
        _bind_turn()
        TurnFilter().filter(record)

    anyio.run(logged_inside_a_turn)

    assert record.transaction_id == "txn-1"
    assert record.turn_message_id == "msg-1"
    assert record.session_id == "sess-1"
    assert record.sender_id == "farmer-app"


def test_an_id_the_caller_passed_is_kept(record):
    record.transaction_id = "txn-explicit"

    async def logged_inside_a_turn():
        _bind_turn()
        TurnFilter().filter(record)

    anyio.run(logged_inside_a_turn)

    assert record.transaction_id == "txn-explicit"


def test_the_request_sees_ids_bound_in_a_child_task():
    """A streamed turn binds its ids in a child task; the access line is
    written by the parent once the stream ends."""

    async def request():
        slot = watch_request_turn_ids()
        async with anyio.create_task_group() as group:
            group.start_soon(_bind_turn_async)
        return slot.ids

    seen = anyio.run(request)

    assert seen.sender_id == "farmer-app"
    assert seen.transaction_id == "txn-1"


async def _bind_turn_async() -> None:
    _bind_turn()


def test_concurrent_turns_keep_their_own_ids():
    seen: dict[str, str] = {}

    async def turn(transaction_id: str) -> None:
        _bind_turn(transaction_id)
        await anyio.sleep(0)
        seen[transaction_id] = current_turn_ids().transaction_id

    async def two_turns():
        _bind_turn("txn-parent")
        async with anyio.create_task_group() as group:
            group.start_soon(turn, "txn-a")
            group.start_soon(turn, "txn-b")

    anyio.run(two_turns)

    assert seen == {"txn-a": "txn-a", "txn-b": "txn-b"}


def test_stderr_prints_fields_after_the_message(record):
    record.component = "intent"
    record.event = "enter"

    line = KeyValueFormatter("%(message)s").format(record)

    assert line == "hello component=intent event=enter"


def test_stderr_joins_a_list_field(record):
    record.provider_ids = ["bpp-a", "bpp-b"]

    line = KeyValueFormatter("%(message)s").format(record)

    assert line == "hello provider_ids=bpp-a,bpp-b"


def test_stderr_puts_fields_on_the_error_line_before_the_traceback():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord(
            "dss.test", logging.ERROR, __file__, 1, "failed", None, sys.exc_info()
        )
    record.transaction_id = "txn-1"

    first, *rest = KeyValueFormatter("%(message)s").format(record).splitlines()

    assert first == "failed transaction_id=txn-1"
    assert "ValueError: boom" in rest[-1]


def test_stderr_hides_the_turn_s_values_in_the_line_and_its_traceback():
    def check() -> str:
        watch_turn_concealment()
        hold_for_telemetry(
            Visibility(values={"«otp_1»": "4821"}, credentials=frozenset({"«otp_1»"}))
        )
        try:
            raise ValueError("OTP 4821 rejected")
        except ValueError:
            record = logging.LogRecord(
                "dss.test",
                logging.ERROR,
                __file__,
                1,
                "OTP %s",
                ("4821",),
                sys.exc_info(),
            )
        record.otp = "4821"
        return KeyValueFormatter("%(message)s").format(record)

    line = Context().run(check)

    assert "«otp_1»" in line
    assert "4821" not in line


def test_another_library_s_line_hides_the_turn_s_values():
    def check() -> str:
        watch_turn_concealment()
        hold_for_telemetry(Visibility(values={"«phone_1»": "9876543210"}))
        record = logging.LogRecord(
            "uvicorn.error", logging.ERROR, __file__, 1, "for 9876543210", None, None
        )
        return ConcealingFormatter(logging.Formatter("%(message)s")).format(record)

    assert Context().run(check) == "for «phone_1»"
