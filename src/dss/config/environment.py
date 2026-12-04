"""The environment variables the DSS reads or sets outside its `DSS_` settings,
grouped by use, so each name is written once."""

from __future__ import annotations

from enum import StrEnum


class Observability(StrEnum):
    OTEL_EXPORTER_OTLP_ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
    OTEL_TRACES_EXPORTER = "OTEL_TRACES_EXPORTER"
    OTEL_LOGS_EXPORTER = "OTEL_LOGS_EXPORTER"
    OTEL_SEMCONV_STABILITY_OPT_IN = "OTEL_SEMCONV_STABILITY_OPT_IN"
    DSS_TRACE_INCLUDE_MESSAGE_CONTENT = "DSS_TRACE_INCLUDE_MESSAGE_CONTENT"
    DSS_LOG_LEVEL = "DSS_LOG_LEVEL"


class SchemaPacks(StrEnum):
    GITHUB_TOKEN = "GITHUB_TOKEN"  # noqa: S105  # a variable name, not a secret


class AzureOpenAI(StrEnum):
    AZURE_OPENAI_ENDPOINT = "AZURE_OPENAI_ENDPOINT"
    AZURE_OPENAI_API_KEY = "AZURE_OPENAI_API_KEY"
