"""The turn's personal values, hidden from whatever a sink is about to export."""

from __future__ import annotations

import contextvars

import anyio

from dss.core.redaction.visibility import Visibility, withholding
from dss.observability.concealment import (
    WITHHELD_IN_TELEMETRY,
    conceal_for_telemetry,
    hold_for_telemetry,
    hold_provisionally,
    release_provisional_hold,
    turn_concealment,
    watch_turn_concealment,
)

PHONE = Visibility(values={"«phone_1»": "9876543210"})
OTP = Visibility(values={"«otp_1»": "4821"}, credentials=frozenset({"«otp_1»"}))


def _in_fresh_context(check) -> None:
    contextvars.Context().run(check)


def test_with_no_turn_a_value_passes_as_it_is() -> None:
    _in_fresh_context(
        lambda: _assert_equal(
            conceal_for_telemetry("call 9876543210"), "call 9876543210"
        )
    )


def test_held_values_from_two_places_are_both_hidden() -> None:
    def check() -> None:
        watch_turn_concealment()
        hold_for_telemetry(PHONE)
        hold_for_telemetry(OTP)

        assert conceal_for_telemetry("9876543210 sent 4821") == "«phone_1» sent «otp_1»"

    _in_fresh_context(check)


def test_a_structure_is_walked_and_a_number_hidden() -> None:
    def check() -> None:
        watch_turn_concealment()
        hold_for_telemetry(OTP)

        assert conceal_for_telemetry({"otp": 4821, "notes": ("OTP 4821", 7)}) == {
            "otp": "«otp_1»",
            "notes": ("OTP «otp_1»", 7),
        }

    _in_fresh_context(check)


def test_a_value_held_in_a_child_task_is_hidden_in_the_parent() -> None:
    async def turn() -> None:
        holder = watch_turn_concealment()
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(_hold_phone)
        assert holder.conceal("9876543210") == "«phone_1»"

    _in_fresh_context(lambda: anyio.run(turn))


async def _hold_phone() -> None:
    hold_for_telemetry(PHONE)


def test_a_raw_value_is_hidden_until_its_tag_is_known() -> None:
    def check() -> None:
        watch_turn_concealment()
        hold_provisionally(withholding(["4821", "ok"]))
        hold_for_telemetry(PHONE)

        assert conceal_for_telemetry("OTP 4821 ok") == "OTP «withheld_1» ok"

        hold_for_telemetry(OTP)
        release_provisional_hold()
        assert conceal_for_telemetry("OTP 4821") == "OTP «otp_1»"

    _in_fresh_context(check)


def test_each_turn_outside_a_request_starts_clean() -> None:
    def check() -> None:
        for _ in range(3):
            with turn_concealment():
                assert conceal_for_telemetry("9876543210") == "9876543210"
                hold_for_telemetry(PHONE)

    _in_fresh_context(check)


def test_a_turn_inside_a_request_keeps_the_request_s_values() -> None:
    def check() -> None:
        watch_turn_concealment()
        hold_for_telemetry(PHONE)

        with turn_concealment():
            pass

        assert conceal_for_telemetry("9876543210") == "«phone_1»"

    _in_fresh_context(check)


class _Broken:
    def conceal_body(self, body: object) -> object:
        raise RuntimeError("boom")

    def merged_with(self, other: object) -> object:
        return self


def test_a_concealer_that_fails_withholds_every_value() -> None:
    def check() -> None:
        watch_turn_concealment()
        hold_for_telemetry(_Broken())

        assert conceal_for_telemetry({"phone": "9876543210"}) == {
            "phone": WITHHELD_IN_TELEMETRY
        }

    _in_fresh_context(check)


def _assert_equal(actual: object, expected: object) -> None:
    assert actual == expected
