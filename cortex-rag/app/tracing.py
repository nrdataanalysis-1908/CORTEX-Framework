"""OpenTelemetry bootstrap for CORTEX API tracing.

Export is opt-in: without an OTLP endpoint, spans are not sent externally.
"""
import os
from functools import wraps
from typing import Any, Callable, TypeVar

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def build_tracer_provider(
    app: FastAPI,
    endpoint: str | None = None,
) -> TracerProvider:
    """Build a provider with bounded service identity and optional OTLP export."""
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": os.getenv("OTEL_SERVICE_NAME", "cortex-rag"),
                "service.version": app.version or "unknown",
            }
        )
    )
    export_endpoint = endpoint or os.getenv(
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
    ) or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if export_endpoint:
        if export_endpoint.rstrip("/").endswith("/v1/traces"):
            resolved_endpoint = export_endpoint
        else:
            resolved_endpoint = f"{export_endpoint.rstrip('/')}/v1/traces"
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=resolved_endpoint))
        )
    return provider


def configure_tracing(app: FastAPI) -> None:
    """Configure framework and database spans, exporting only when OTLP is set."""
    trace.set_tracer_provider(build_tracer_provider(app))
    FastAPIInstrumentor.instrument_app(app)
    HTTPXClientInstrumentor().instrument()
    PsycopgInstrumentor().instrument()


F = TypeVar("F", bound=Callable[..., Any])


def traced_operation(name: str):
    """Create a stable semantic span without recording function arguments."""
    if not name.startswith("cortex."):
        raise ValueError("CORTEX operation spans must use the cortex. namespace.")

    def decorate(function: F) -> F:
        @wraps(function)
        def wrapped(*args, **kwargs):
            tracer = trace.get_tracer("cortex.rag")
            with tracer.start_as_current_span(name) as span:
                span.set_attribute("cortex.operation", name)
                return function(*args, **kwargs)

        return wrapped  # type: ignore[return-value]

    return decorate


def set_span_attribute(name: str, value: str | bool | int | float) -> None:
    """Set one explicitly selected, low-cardinality operational attribute."""
    if not name.startswith("cortex."):
        raise ValueError("CORTEX span attributes must use the cortex. namespace.")
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute(name, value)
