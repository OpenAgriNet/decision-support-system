"""Tier 2 — a turn's personal values never leave in a span or a log record."""

from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Iterator

import pytest
from opentelemetry.sdk._logs.export import (
    InMemoryLogRecordExporter,
    SimpleLogRecordProcessor,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import Status, StatusCode

from dss.adapters.observability.concealment import ConcealingSpanProcessor
from dss.adapters.observability.logs import _DSS_LOGGER, configure_logs, reset_logs
from dss.core.redaction.visibility import Visibility
from dss.observability.concealment import (
    WITHHELD_IN_TELEMETRY,
    hold_for_telemetry,
    watch_turn_concealment,
)

OTP = "4821"
HOLDS_OTP = Visibility(values={"«otp_1»": OTP}, credentials=frozenset({"«otp_1»"}))


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def tracer(spans: InMemorySpanExporter):
    provider = TracerProvider()
    provider.add_span_processor(ConcealingSpanProcessor(SimpleSpanProcessor(spans)))
    return provider.get_tracer("test")


def _exported(spans: InMemorySpanExporter) -> str:
    # Read back from JSON: `to_json` escapes the tags' « and ».
    return " ".join(
        json.dumps(json.loads(span.to_json()), ensure_ascii=False)
        for span in spans.get_finished_spans()
    )


def _in_a_turn(check) -> None:
    def run() -> None:
        watch_turn_concealment()
        check()

    contextvars.Context().run(run)


def test_a_value_held_after_the_span_started_is_hidden(tracer, spans) -> None:
    def check() -> None:
        with tracer.start_as_current_span("dss.turn") as span:
            hold_for_telemetry(HOLDS_OTP)
            span.set_attribute("provider_response", f"OTP {OTP} expired")

    _in_a_turn(check)

    assert "«otp_1»" in _exported(spans)
    assert OTP not in _exported(spans)


def test_a_span_ended_outside_its_turn_is_still_hidden(tracer, spans) -> None:
    started = {}

    def check() -> None:
        hold_for_telemetry(HOLDS_OTP)
        started["span"] = tracer.start_span("dss.stage.provider_action")
        started["span"].set_attribute("otp", OTP)

    _in_a_turn(check)
    contextvars.Context().run(started["span"].end)

    assert OTP not in _exported(spans)


def test_lists_events_and_status_are_hidden(tracer, spans) -> None:
    def check() -> None:
        hold_for_telemetry(HOLDS_OTP)
        with tracer.start_as_current_span("dss.turn") as span:
            span.set_attribute("codes", [OTP, "other"])
            span.add_event("exception", {"exception.message": f"bad OTP {OTP}"})
            span.set_status(Status(StatusCode.ERROR, f"OTP {OTP}"))

    _in_a_turn(check)

    assert OTP not in _exported(spans)
    [span] = spans.get_finished_spans()
    assert span.attributes["codes"] == ("«otp_1»", "other")


class _Broken:
    def conceal_body(self, body: object) -> object:
        raise RuntimeError("boom")

    def merged_with(self, other: object) -> object:
        return self


def test_a_concealer_that_fails_withholds_the_span_s_values(tracer, spans) -> None:
    def check() -> None:
        hold_for_telemetry(_Broken())
        with tracer.start_as_current_span("dss.turn") as span:
            span.set_attribute("otp", OTP)

    _in_a_turn(check)

    [span] = spans.get_finished_spans()
    assert span.attributes["otp"] == WITHHELD_IN_TELEMETRY


@pytest.fixture
def records() -> Iterator[InMemoryLogRecordExporter]:
    exporter = InMemoryLogRecordExporter()
    configure_logs(record_processor=SimpleLogRecordProcessor(exporter))
    dss_logger = logging.getLogger(_DSS_LOGGER)
    before = dss_logger.level
    dss_logger.setLevel(logging.INFO)
    yield exporter
    dss_logger.setLevel(before)
    reset_logs()


def test_a_log_record_s_body_fields_and_exception_are_hidden(records) -> None:
    def check() -> None:
        hold_for_telemetry(HOLDS_OTP)
        try:
            raise ValueError(f"input_value='{OTP}'")
        except ValueError:
            logging.getLogger("dss.http").exception(
                "request failed for %s", OTP, extra={"otp": OTP}
            )

    _in_a_turn(check)

    [record] = [entry.log_record for entry in records.get_finished_logs()]
    exported = f"{record.body} {dict(record.attributes)}"
    assert "«otp_1»" in exported
    assert OTP not in exported
