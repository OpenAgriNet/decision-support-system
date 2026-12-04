"""Hides a turn's personal values from every span and log record on its way out.

Wraps the exporting processor rather than sitting beside it: every processor
gets the same span object, so one beside the exporter could not change what
it sends.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry.sdk._logs import LogRecordProcessor
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.trace import Link, Status

from dss.observability.concealment import (
    TurnConcealment,
    conceal_for_telemetry,
    current_turn_concealment,
)

if TYPE_CHECKING:
    from opentelemetry.context import Context
    from opentelemetry.sdk._logs import ReadWriteLogRecord
    from opentelemetry.sdk.trace import Span
    from opentelemetry.util.types import Attributes


class ConcealingSpanProcessor(SpanProcessor):
    """The turn is found when a span starts, and its values read when it ends:
    a span can end in another context, and values are held mid-turn."""

    def __init__(self, inner: SpanProcessor) -> None:
        self._inner = inner
        self._turn_by_span: dict[int, TurnConcealment] = {}

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        concealment = current_turn_concealment()
        if concealment is not None:
            self._turn_by_span[span.context.span_id] = concealment
        self._inner.on_start(span, parent_context=parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        concealment = (
            self._turn_by_span.pop(span.context.span_id, None)
            or current_turn_concealment()
        )
        self._inner.on_end(
            span if concealment is None else _concealed_span(span, concealment)
        )

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


class ConcealingLogRecordProcessor(LogRecordProcessor):
    """Conceals after the record is built: the handler reads the exception's
    message and stack itself, past any logging filter."""

    def __init__(self, inner: LogRecordProcessor) -> None:
        self._inner = inner

    def on_emit(self, log_record: ReadWriteLogRecord) -> None:
        record = log_record.log_record
        record.body = conceal_for_telemetry(record.body)
        if record.attributes:
            for key, value in dict(record.attributes).items():
                record.attributes[key] = conceal_for_telemetry(value)
        self._inner.on_emit(log_record)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def _concealed_span(span: ReadableSpan, concealment: TurnConcealment) -> ReadableSpan:
    def conceal(attributes: Attributes) -> Attributes:
        if not attributes:
            return attributes
        return conceal_for_telemetry(dict(attributes), concealment=concealment)

    return ReadableSpan(
        name=conceal_for_telemetry(span.name, concealment=concealment),
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=conceal(span.attributes),
        events=[
            Event(event.name, conceal(event.attributes), event.timestamp)
            for event in span.events
        ],
        links=[Link(link.context, conceal(link.attributes)) for link in span.links],
        kind=span.kind,
        status=Status(
            span.status.status_code,
            conceal_for_telemetry(span.status.description, concealment=concealment),
        ),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )
