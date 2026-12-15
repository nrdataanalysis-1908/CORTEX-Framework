"""Privacy-bounded OpenTelemetry log export for CORTEX operational events."""
from __future__ import annotations

import copy
import json
import logging
import os
from typing import Any

from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.logs import SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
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


class _SanitizedOTLPHandler(logging.Handler):
    def __init__(
        self, level: int = logging.INFO, *, logger_provider: LoggerProvider
    ) -> None:
        super().__init__(level=level)
        self._logger_provider = logger_provider

    def emit(self, record: logging.LogRecord) -> None:
        sanitized = _sanitized_record(record)
        attributes = {}
        for field in _ALLOWED_FIELDS:
            value = getattr(record, field, None)
            if isinstance(value, str):
                attributes[field] = value[:256]
            elif isinstance(value, (int, float, bool)):
                attributes[field] = value
        if record.levelno >= logging.CRITICAL:
            severity = SeverityNumber.FATAL
        elif record.levelno >= logging.ERROR:
            severity = SeverityNumber.ERROR
        elif record.levelno >= logging.WARNING:
            severity = SeverityNumber.WARN
        elif record.levelno >= logging.INFO:
            severity = SeverityNumber.INFO
        elif record.levelno >= logging.DEBUG:
            severity = SeverityNumber.DEBUG
        else:
            severity = SeverityNumber.UNSPECIFIED
        try:
            self._logger_provider.get_logger(record.name).emit(
                timestamp=int(record.created * 1_000_000_000),
                severity_number=severity,
                severity_text=record.levelname,
                body=sanitized.getMessage(),
                attributes=attributes,
            )
        except Exception:
            logging.getLogger("cortex.otel_export").warning("otlp_log_export_failed")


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
