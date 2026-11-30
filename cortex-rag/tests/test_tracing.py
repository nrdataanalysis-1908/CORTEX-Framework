from fastapi import FastAPI
import pytest

from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from app.tracing import build_trace_sampler, build_tracer_provider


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
