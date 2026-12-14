from fastapi import FastAPI
import pytest

from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from app.tracing import (
    attach_trace_context,
    build_trace_sampler,
    build_tracer_provider,
    detach_trace_context,
    inject_trace_context,
)


def test_tracer_provider_has_service_identity_without_exporter(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    app = FastAPI(version="test")

    provider = build_tracer_provider(app)

    assert provider.resource.attributes["service.name"] == "cortex-rag"
    assert provider.resource.attributes["service.version"] == "test"
    assert isinstance(provider.sampler, ParentBased)


@pytest.mark.parametrize("ratio", ["0", "0.25", "1"])
def test_trace_sampler_accepts_valid_ratio(monkeypatch, ratio):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", ratio)

    sampler = build_trace_sampler()

    assert isinstance(sampler, ParentBased)
    assert isinstance(sampler._root, TraceIdRatioBased)


@pytest.mark.parametrize("ratio", ["-0.1", "1.1", "invalid"])
def test_trace_sampler_rejects_invalid_ratio(monkeypatch, ratio):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", ratio)

    with pytest.raises(ValueError, match="OTEL_TRACES_SAMPLER_ARG"):
        build_trace_sampler()


def test_semantic_operation_span_uses_safe_metadata_only(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.tracing import traced_operation

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("app.tracing.trace.get_tracer", provider.get_tracer)

    @traced_operation("cortex.rag.test_operation")
    def operation(secret_prompt):
        return len(secret_prompt)

    assert operation("private user content") == len("private user content")

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "cortex.rag.test_operation"
    assert span.attributes["cortex.operation"] == "cortex.rag.test_operation"
    assert "private user content" not in str(span.attributes)
    provider.shutdown()


def test_semantic_operation_span_sanitizes_exception_telemetry(monkeypatch):
    from opentelemetry.sdk.trace import StatusCode, TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.tracing import traced_operation

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("app.tracing.trace.get_tracer", provider.get_tracer)

    @traced_operation("cortex.rag.sensitive_failure")
    def operation():
        raise RuntimeError("private document fragment")

    with pytest.raises(RuntimeError, match="private document fragment"):
        operation()

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.status.status_code is StatusCode.ERROR
    assert not span.events
    assert "private document fragment" not in str(span.attributes)
    provider.shutdown()


def test_w3c_trace_context_propagates_parent_and_restores_context():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("cortex.tests")

    with tracer.start_as_current_span("upstream") as upstream:
        carrier = inject_trace_context()

    assert "traceparent" in carrier
    assert "tracestate" not in carrier or carrier["tracestate"] == ""

    token = attach_trace_context(carrier)
    try:
        with tracer.start_as_current_span("downstream"):
            pass
    finally:
        detach_trace_context(token)

    spans = {span.name: span for span in exporter.get_finished_spans()}
    downstream = spans["downstream"]
    assert downstream.context.trace_id == upstream.context.trace_id
    assert downstream.parent.span_id == upstream.context.span_id
    provider.shutdown()


def test_w3c_trace_context_does_not_propagate_baggage_or_payload():
    carrier = {
        "authorization": "secret-token",
        "payload": "private document text",
        "baggage": "tenant=private",
    }

    result = inject_trace_context(carrier)

    assert set(result) <= {"traceparent", "tracestate"}
    assert "authorization" not in result
    assert "payload" not in result
    assert "baggage" not in result


@pytest.mark.parametrize(
    ("signal_endpoint", "generic_endpoint", "expected"),
    [
        ("https://collector.example/custom/traces", None, "https://collector.example/custom/traces"),
        (None, "https://collector.example", "https://collector.example/v1/traces"),
    ],
)
def test_otlp_endpoint_resolution_respects_signal_specific_endpoint(
    monkeypatch, signal_endpoint, generic_endpoint, expected
):
    from unittest.mock import patch

    from app.tracing import build_tracer_provider

    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    if signal_endpoint:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", signal_endpoint)
    if generic_endpoint:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", generic_endpoint)

    with patch("app.tracing.OTLPSpanExporter") as exporter:
        provider = build_tracer_provider(FastAPI(version="test"))
        assert exporter.call_args.kwargs["endpoint"] == expected
        provider.shutdown()
