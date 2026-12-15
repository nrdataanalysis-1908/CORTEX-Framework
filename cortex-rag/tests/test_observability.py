import logging

from types import SimpleNamespace

from app.observability import metrics_snapshot, record_ai_call, record_request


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



def test_ai_metrics_aggregate_tokens_latency_and_failures_without_payloads():
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=35, total_tokens=155)
    response = SimpleNamespace(usage=usage)
    before = metrics_snapshot()["ai_metrics"]
    record_ai_call("chat.completions.create", "gpt-test", 42.5, response=response)
    record_ai_call("chat.completions.create", "gpt-test", 12.0, failed=True)
    after = metrics_snapshot()["ai_metrics"]
    item = next(
        metric for metric in after
        if metric["operation"] == "chat.completions.create"
        and metric["model"] == "gpt-test"
    )
    previous = next(
        (metric for metric in before
         if metric["operation"] == "chat.completions.create"
         and metric["model"] == "gpt-test"),
        None,
    )
    assert item["request_count"] == (previous["request_count"] if previous else 0) + 2
    assert item["error_count"] == (previous["error_count"] if previous else 0) + 1
    assert item["prompt_tokens"] == (previous["prompt_tokens"] if previous else 0) + 120
    assert item["completion_tokens"] == (previous["completion_tokens"] if previous else 0) + 35
    assert item["total_tokens"] == (previous["total_tokens"] if previous else 0) + 155
    assert item["average_duration_ms"] > 0
    assert "prompt" not in str(after).lower() or "prompt_tokens" in str(after).lower()


def test_ai_metrics_ignore_unregistered_operation_labels():
    before = metrics_snapshot()["ai_metrics"]
    record_ai_call("chat.completions.create.user-controlled", "gpt-test", 1.0)
    assert metrics_snapshot()["ai_metrics"] == before
