import logging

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


def test_five_minute_window_tracks_throughput_errors_and_latency():
    before = metrics_snapshot()["window_5m"]
    record_request("GET", "/health", 200, 8.0, "window-success")
    record_request("POST", "/ask", 503, 80.0, "window-error")
    after = metrics_snapshot()["window_5m"]

    assert after["window_seconds"] == 300
    assert after["request_count"] == before["request_count"] + 2
    assert after["server_error_count"] == before["server_error_count"] + 1
    assert 0 <= after["server_error_rate"] <= 1
    assert after["requests_per_second"] > 0
    assert after["latency_ms"]["sample_count"] == before["latency_ms"]["sample_count"] + 2
    assert after["latency_ms"]["p50"] is not None
    assert after["latency_ms"]["p95"] is not None
    assert after["latency_ms"]["p99"] is not None


def test_metrics_snapshot_contains_no_request_payload_or_identifiers():
    snapshot = metrics_snapshot()
    serialized = str(snapshot).lower()
    assert "prompt" not in serialized
    assert "document" not in serialized
    assert "request_id" not in serialized
    assert "trace_id" not in serialized
    assert "api_key" not in serialized
