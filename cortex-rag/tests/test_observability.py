import logging
import re

from fastapi.testclient import TestClient

from app.main import app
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


def test_http_request_log_contains_trace_correlation(caplog):
    with caplog.at_level(logging.INFO, logger="cortex.request"):
        response = TestClient(app).get("/health")

    assert response.status_code == 200
    record = next(
        item for item in reversed(caplog.records)
        if item.name == "cortex.request" and item.getMessage() == "http_request"
    )
    assert re.fullmatch(r"[0-9a-f]{32}", record.trace_id)
    assert re.fullmatch(r"[0-9a-f]{16}", record.span_id)
    assert record.request_id == response.headers["X-Request-ID"]
    assert not any(
        field in record.__dict__
        for field in ("question", "prompt", "document", "authorization", "api_key")
    )


def test_record_request_omits_trace_fields_when_context_is_absent(caplog):
    with caplog.at_level(logging.INFO, logger="cortex.request"):
        record_request("GET", "/health", 200, 1.0, "request-without-trace")

    record = next(
        item for item in reversed(caplog.records)
        if item.name == "cortex.request" and item.request_id == "request-without-trace"
    )
    assert not hasattr(record, "trace_id")
    assert not hasattr(record, "span_id")
