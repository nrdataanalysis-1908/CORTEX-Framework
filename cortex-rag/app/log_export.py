"""Privacy-bounded OpenTelemetry log export for CORTEX operational events."""
from __future__ import annotations

import copy
import json
import logging
import os
from typing import Any

from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource

_ALLOWED_FIELDS = {
    "method",
    "path",
    "status_code",
    "duration_ms",
    "request_id",
    "trace_id",
    "span_id",
    "operation",
    "attempt",
    "attempts",
    "delay_seconds",
}


def _sanitized_record(record: logging.LogRecord) -> logging.LogRecord:
    """Copy a record into a JSON body containing only bounded operational fields."""
    sanitized = copy.copy(record)
    payload: dict[str, Any] = {
        "event": record.getMessage()[:128],
        "level": record.levelname,
        "logger": record.name,
    }
    for field in _ALLOWED_FIELDS:
        if hasattr(record, field):
            value = getattr(record, field)
            if isinstance(value, (str, int, float, bool)) or value is None:
                payload[field] = value[:256] if isinstance(value, str) else value

    sanitized.msg = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    sanitized.args = ()
    sanitized.exc_info = None
    sanitized.exc_text = None
    sanitized.stack_info = None

    standard_fields = set(logging.makeLogRecord({}).__dict__)
    for field in tuple(sanitized.__dict__):
        if field not in standard_fields and field not in _ALLOWED_FIELDS:
            delattr(sanitized, field)
    return sanitized


class _SanitizedOTLPHandler(LoggingHandler):
    def emit(self, record: logging.LogRecord) -> None:
        super().emit(_sanitized_record(record))


def configure_log_export(app) -> tuple[LoggerProvider, logging.Handler] | None:
    """Export only the CORTEX request logger when an OTLP endpoint is configured."""
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT") or os.getenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    if not endpoint:
        return None

    endpoint = endpoint.rstrip("/")
    if not endpoint.endswith("/v1/logs"):
        endpoint = f"{endpoint}/v1/logs"

    provider = LoggerProvider(
        resource=Resource.create(
            {
                "service.name": os.getenv("OTEL_SERVICE_NAME", "cortex-rag"),
                "service.version": app.version or "unknown",
            }
        )
    )
    provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint))
    )
    handler = _SanitizedOTLPHandler(level=logging.INFO, logger_provider=provider)
    logging.getLogger("cortex.request").addHandler(handler)
    return provider, handler


def shutdown_log_export(
    configured: tuple[LoggerProvider, logging.Handler] | None,
) -> None:
    if configured is None:
        return
    provider, handler = configured
    logging.getLogger("cortex.request").removeHandler(handler)
    provider.shutdown()
