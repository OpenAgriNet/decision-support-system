"""Tier 2 — the real boot, against a local OTLP server.

Guards a fact about logfire, not our code: logfire would export the spans
itself, unconcealed, unless we stop it. A logfire upgrade that changes how it
builds its exporters fails here.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Iterator

import pytest
from opentelemetry import trace
from pytest_httpserver import HTTPServer

from dss.adapters.observability.tracing import configure_telemetry
from dss.core.redaction.visibility import Visibility
from dss.observability.concealment import hold_for_telemetry, watch_turn_concealment

OTP = "4821"
SPAN_NAME = "dss.boot_check"


@pytest.fixture
def collector(
    httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> Iterator[HTTPServer]:
    httpserver.expect_request("/v1/traces").respond_with_data("")
    httpserver.expect_request("/v1/logs").respond_with_data("")
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT", httpserver.url_for("/").rstrip("/")
    )
    monkeypatch.setenv("OTEL_METRICS_EXPORTER", "none")
    monkeypatch.delenv("OTEL_TRACES_EXPORTER", raising=False)
    monkeypatch.delenv("OTEL_LOGS_EXPORTER", raising=False)
    monkeypatch.setattr("pydantic_ai.agent.Agent.instrument_all", lambda *_a: None)
    yield httpserver
    # Leave no exporter pointing at a server that is about to stop.
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    configure_telemetry()
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    configure_telemetry()


def _run_a_turn_holding_the_otp() -> None:
    def turn() -> None:
        watch_turn_concealment()
        hold_for_telemetry(
            Visibility(values={"«otp_1»": OTP}, credentials=frozenset({"«otp_1»"}))
        )
        with trace.get_tracer("test").start_as_current_span(SPAN_NAME) as span:
            span.set_attribute("provider_response", f"OTP {OTP} expired")
            logging.getLogger("dss.test").warning("OTP %s refused", OTP)

    contextvars.Context().run(turn)
    trace.get_tracer_provider().force_flush()
    _flush_logs()


def _flush_logs() -> None:
    from dss.adapters.observability import logs

    if logs._provider is not None:
        logs._provider.force_flush()


def _bodies(server: HTTPServer, path: str) -> list[bytes]:
    return [request.data for request, _ in server.log if request.path == path]


def _span_names(server: HTTPServer) -> list[str]:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    names = []
    for body in _bodies(server, "/v1/traces"):
        request = ExportTraceServiceRequest.FromString(body)
        names += [
            span.name
            for resource in request.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]
    return names


def test_one_concealed_copy_of_each_span_and_log_leaves(collector: HTTPServer) -> None:
    configure_telemetry()

    _run_a_turn_holding_the_otp()

    traces = b"".join(_bodies(collector, "/v1/traces"))
    assert _span_names(collector).count(SPAN_NAME) == 1
    assert "«otp_1»".encode() in traces
    assert OTP.encode() not in traces
    logs = b"".join(_bodies(collector, "/v1/logs"))
    assert "«otp_1»".encode() in logs
    assert OTP.encode() not in logs


def test_a_deployer_who_turned_traces_off_gets_none(
    collector: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    configure_telemetry()

    _run_a_turn_holding_the_otp()

    assert _bodies(collector, "/v1/traces") == []
