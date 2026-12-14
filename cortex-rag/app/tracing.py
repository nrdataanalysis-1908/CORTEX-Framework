"""OpenTelemetry bootstrap for CORTEX API tracing.

Export is opt-in: without an OTLP endpoint, spans are not sent externally.
"""
import os
from functools import wraps
from typing import Any, Callable, Mapping, MutableMapping, TypeVar

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.context import attach, detach
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider, Status, StatusCode
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


_W3C_TRACE_CONTEXT = TraceContextTextMapPropagator()


def build_trace_sampler():
    """Build a parent-based sampler with a validated root sampling ratio."""
    raw_ratio = os.getenv("OTEL_TRACES_SAMPLER_ARG", "1.0")
    try:
        ratio = float(raw_ratio)
    except ValueError as exc:
        raise ValueError("OTEL_TRACES_SAMPLER_ARG must be a number between 0 and 1.") from exc
    if not 0.0 <= ratio <= 1.0:
        raise ValueError("OTEL_TRACES_SAMPLER_ARG must be between 0 and 1.")
    return ParentBased(root=TraceIdRatioBased(ratio))


def build_tracer_provider(
    app: FastAPI,
    endpoint: str | None = None,
) -> TracerProvider:
    """Build a provider with bounded service identity, sampling, and optional OTLP export."""
    provider = TracerProvider(
        sampler=build_trace_sampler(),
        resource=Resource.create(
            {
                "service.name": os.getenv("OTEL_SERVICE_NAME", "cortex-rag"),
                "service.version": app.version or "unknown",
            }
        )
    )
    signal_endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    export_endpoint = endpoint or signal_endpoint or os.getenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    if export_endpoint:
        # Signal-specific and explicit endpoints are already fully qualified;
        # only the generic OTLP endpoint receives the traces path suffix.
        resolved_endpoint = (
            export_endpoint
            if endpoint or signal_endpoint
            else f"{export_endpoint.rstrip('/')}/v1/traces"
        )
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


def configure_worker_tracing() -> TracerProvider:
    """Configure an independent provider inside the isolated PDF process."""
    provider = TracerProvider(
        sampler=build_trace_sampler(),
        resource=Resource.create(
            {
                "service.name": "cortex-pdf-worker",
                "service.version": os.getenv("CORTEX_SERVICE_VERSION", "unknown"),
            }
        ),
    )
    signal_endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    export_endpoint = signal_endpoint or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if export_endpoint:
        resolved_endpoint = (
            export_endpoint
            if signal_endpoint
            else f"{export_endpoint.rstrip('/')}/v1/traces"
        )
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=resolved_endpoint))
        )
    trace.set_tracer_provider(provider)
    return provider


F = TypeVar("F", bound=Callable[..., Any])


def traced_operation(name: str):
    """Create a stable semantic span without recording arguments or exception payloads."""
    if not name.startswith("cortex."):
        raise ValueError("CORTEX operation spans must use the cortex. namespace.")

    def decorate(function: F) -> F:
        @wraps(function)
        def wrapped(*args, **kwargs):
            tracer = trace.get_tracer("cortex.rag")
            with tracer.start_as_current_span(
                name,
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                span.set_attribute("cortex.operation", name)
                try:
                    return function(*args, **kwargs)
                except Exception as exc:
                    # Exception messages and stack traces may contain user or provider data.
                    span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                    raise

        return wrapped  # type: ignore[return-value]

    return decorate


def set_span_attribute(name: str, value: str | bool | int | float) -> None:
    """Set one explicitly selected, low-cardinality operational attribute."""
    if not name.startswith("cortex."):
        raise ValueError("CORTEX span attributes must use the cortex. namespace.")
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute(name, value)


def inject_trace_context(
    carrier: MutableMapping[str, str] | None = None,
) -> MutableMapping[str, str]:
    """Inject W3C trace context into a transport carrier.

    Only traceparent and tracestate are propagated. Existing carrier entries
    are cleared so unrelated headers, baggage, and application payloads cannot
    cross the process boundary.
    """
    target = carrier if carrier is not None else {}
    target.clear()
    _W3C_TRACE_CONTEXT.inject(target)
    return target


def attach_trace_context(carrier: Mapping[str, str]):
    """Attach a remote W3C parent context and return its detach token."""
    return attach(_W3C_TRACE_CONTEXT.extract(carrier))


def detach_trace_context(token) -> None:
    """Restore the previous execution context after a remote operation."""
    detach(token)
