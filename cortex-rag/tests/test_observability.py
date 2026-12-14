from app.observability import metrics_snapshot, record_request


def test_metrics_snapshot_exposes_request_count_and_latency():
    before = metrics_snapshot()["request_count"]
    record_request("GET", "/health", 200, 12.5, "test-request")
    snapshot = metrics_snapshot()

    assert snapshot["request_count"] == before + 1
    assert snapshot["server_error_count"] >= 0
    assert snapshot["latency_ms"]["sample_count"] >= 1
    assert snapshot["latency_ms"]["p50"] is not None
    assert snapshot["scope"] == "process_local"


def test_error_rate_counts_server_errors():
    before = metrics_snapshot()
    record_request("POST", "/ask", 502, 30.0, "test-error")
    after = metrics_snapshot()

    assert after["server_error_count"] == before["server_error_count"] + 1


def test_request_logs_include_active_trace_and_span_ids(caplog):
    from opentelemetry import trace
    from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

    caplog.set_level("INFO", logger="cortex.request")
    span = NonRecordingSpan(SpanContext(
        trace_id=0x0123456789abcdef0123456789abcdef,
        span_id=0x0123456789abcdef,
        is_remote=False,
        trace_flags=TraceFlags.SAMPLED,
    ))
    with trace.use_span(span, end_on_exit=False):
        record_request("GET", "/health", 200, 1.25, "correlated-request")

    record = next(item for item in reversed(caplog.records) if item.getMessage() == "http_request")
    assert record.trace_id == "0123456789abcdef0123456789abcdef"
    assert record.span_id == "0123456789abcdef"
    assert record.request_id == "correlated-request"

    import json
    from app.main import JsonFormatter

    payload = json.loads(JsonFormatter().format(record))
    assert payload["trace_id"] == "0123456789abcdef0123456789abcdef"
    assert payload["span_id"] == "0123456789abcdef"
