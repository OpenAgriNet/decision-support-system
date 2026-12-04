"""Sends the app's log lines to the same endpoint as spans and metrics.

- Ids as fields, not text, so a dashboard can join a log line to its span.
- Every line gets the turn's ids, so HyperDX can filter a turn or a sender.
- The handler's INFO level is the PII guard: DEBUG lines hold farmer words.
- Stderr gets the span ids as fields too; the OTLP bridge has its own columns.
- This module builds the logger provider, not logfire, so it can hide the
  turn's personal values from every record before it is sent.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from opentelemetry import trace

from dss.adapters.observability.concealment import ConcealingLogRecordProcessor
from dss.observability.log_fields import TurnFilter

if TYPE_CHECKING:
    from opentelemetry.sdk._logs import LoggerProvider, LogRecordProcessor

logger = logging.getLogger(__name__)

# Not the root logger: that would also export uvicorn's and every library's lines.
_DSS_LOGGER = "dss"

# Lets a second `configure_logs` find our handler instead of adding another.
_MARKER = "_dss_otel_handler"

_provider: LoggerProvider | None = None


def configure_logs(*, record_processor: LogRecordProcessor | None = None) -> None:
    """Bridge the `dss` logger to OTLP at INFO and above.

    - Only `configure_telemetry` calls this, so logs never run without tracing.
    - `record_processor` replaces the exporting one, so a test can read the
      records back; it is wrapped like the real one, so concealing is tested.
    """

    global _provider

    # The SDK's own `LoggingHandler` is deprecated and warns when built.
    from opentelemetry.instrumentation.logging.handler import LoggingHandler
    from opentelemetry.sdk._logs import LoggerProvider as SdkLoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

    _detach()

    if record_processor is None:
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter

        record_processor = BatchLogRecordProcessor(OTLPLogExporter())
    logger_provider = SdkLoggerProvider()
    logger_provider.add_log_record_processor(
        ConcealingLogRecordProcessor(record_processor)
    )

    # On the handler, not the logger: DEBUG still prints locally, never exports.
    handler = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
    handler.addFilter(TurnFilter())
    setattr(handler, _MARKER, True)
    logging.getLogger(_DSS_LOGGER).addHandler(handler)

    _provider = logger_provider


def reset_logs() -> None:
    """Take the bridge away, so a later boot without an endpoint starts clean."""

    global _provider

    _detach()
    _provider = None


def _detach() -> None:
    """Remove our handler and flush it.

    Shut down, not dropped: the batch still holds lines that may explain a reload.
    """

    dss_logger = logging.getLogger(_DSS_LOGGER)
    for handler in [h for h in dss_logger.handlers if getattr(h, _MARKER, False)]:
        dss_logger.removeHandler(handler)

    if _provider is not None:
        _provider.shutdown()


class SpanIdsFilter(logging.Filter):
    """Adds the active span's ids, in the hex Langfuse shows, to each record.

    For stderr only, so a local line pastes straight into Langfuse. Outside a
    span, as in every local run without an OTLP endpoint, they are left off.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            record.trace_id = format(span_context.trace_id, "032x")
            record.span_id = format(span_context.span_id, "016x")
        return True
