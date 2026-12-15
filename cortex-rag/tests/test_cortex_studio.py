from fastapi.testclient import TestClient
import httpx

from app.config import settings
from app.main import app
import app.cortex_studio as studio


TRACE_ID = "0123456789abcdef0123456789abcdef"
API_KEY = "test_token_with_at_least_32_characters"


def _client(monkeypatch, handler):
    settings.api_access_token = API_KEY
    transport = httpx.MockTransport(handler)

    class MockAsyncClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(studio.httpx, "AsyncClient", MockAsyncClient)
    return TestClient(app)


def test_studio_trace_list_requires_api_key():
    settings.api_access_token = API_KEY
    response = TestClient(app).get("/studio/traces")
    assert response.status_code == 401


def test_studio_trace_list_returns_allowlisted_metadata(monkeypatch):
    def handler(request):
        assert request.url.path == "/api/search"
        return httpx.Response(200, json={"traces": [{
            "traceID": TRACE_ID,
            "rootServiceName": "cortex-rag",
            "rootTraceName": "POST /ask",
            "startTimeUnixNano": "1000000",
            "durationMs": 12.5,
            "spanCount": 3,
            "attributes": {"secret": "must-not-leak"},
        }, {"traceID": "invalid"}]})

    response = _client(monkeypatch, handler).get(
        "/studio/traces?limit=10&lookback_seconds=3600",
        headers={"X-API-Key": API_KEY},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["traces"][0]["trace_id"] == TRACE_ID
    assert "attributes" not in body["traces"][0]


def test_studio_trace_detail_flattens_spans_without_attributes(monkeypatch):
    def handler(request):
        assert request.url.path == f"/api/traces/{TRACE_ID}"
        return httpx.Response(200, json={"batches": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "cortex-rag"}}]},
            "scopeSpans": [{"spans": [{
                "spanId": "abcdef0123456789",
                "parentSpanId": "",
                "name": "POST /ask",
                "startTimeUnixNano": "1000000",
                "endTimeUnixNano": "6000000",
                "attributes": [{"key": "prompt", "value": {"stringValue": "private"}}],
                "status": {"code": 1},
            }]}],
        }]})

    response = _client(monkeypatch, handler).get(
        f"/studio/traces/{TRACE_ID}", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["span_count"] == 1
    span = body["spans"][0]
    assert span["service_name"] == "cortex-rag"
    assert span["duration_ms"] == 5
    assert span["depth"] == 0
    assert span["parent_span_id"] is None
    assert "attributes" not in span
    assert "private" not in response.text


def test_studio_trace_detail_rejects_invalid_trace_id():
    settings.api_access_token = API_KEY
    response = TestClient(app).get(
        "/studio/traces/not-a-trace", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 422


def test_studio_maps_tempo_failure_to_service_unavailable(monkeypatch):
    def handler(request):
        return httpx.Response(503)

    response = _client(monkeypatch, handler).get(
        "/studio/traces", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 503


def test_studio_ui_is_served_without_exposing_trace_data():
    response = TestClient(app).get("/studio/ui")
    assert response.status_code == 200
    assert "CORTEX Studio" in response.text
    assert "X-API-Key" in response.text
    assert "/studio/traces" in response.text
    assert "localStorage" not in response.text


def test_studio_span_depth_tracks_parent_hierarchy_and_breaks_cycles():
    spans = [
        {"span_id": "root", "parent_span_id": None},
        {"span_id": "child", "parent_span_id": "root"},
        {"span_id": "grandchild", "parent_span_id": "child"},
        {"span_id": "cycle-a", "parent_span_id": "cycle-b"},
        {"span_id": "cycle-b", "parent_span_id": "cycle-a"},
        {"span_id": "orphan", "parent_span_id": "missing"},
    ]

    result = studio._add_span_depths(spans)

    assert [item["depth"] for item in result] == [0, 1, 2, 0, 0, 0]


def test_studio_ui_renders_span_hierarchy():
    response = TestClient(app).get("/studio/ui")
    assert response.status_code == 200
    assert "parent_span_id" in response.text
    assert "s.depth" in response.text
    assert "Hierarquia por parent span" in response.text


def test_studio_ui_exposes_client_side_trace_filters():
    response = TestClient(app).get("/studio/ui")
    assert response.status_code == 200
    assert 'id="traceSearch"' in response.text
    assert 'id="statusFilter"' in response.text
    assert "Nenhuma execução corresponde aos filtros." in response.text
    assert "t.root_trace_name,t.root_service_name,t.trace_id" in response.text


def test_studio_metrics_endpoint_requires_api_key():
    settings.api_access_token = API_KEY
    response = TestClient(app).get("/studio/metrics")
    assert response.status_code == 401


def test_studio_metrics_endpoint_returns_sanitized_operational_snapshot():
    settings.api_access_token = API_KEY
    response = TestClient(app).get(
        "/studio/metrics", headers={"X-API-Key": API_KEY}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "process_local"
    assert "request_count" in body
    assert "latency_ms" in body
    assert "window_5m" in body
    assert "upstream_circuit_breaker" in body
    assert "upstream_retries" in body
    assert "upstream_bulkheads" in body
    assert "groundedness_evaluator" in body
    assert "request_id" not in response.text
    assert "trace_id" not in response.text
    assert "prompt" not in response.text.lower()
    assert "document" not in response.text.lower()


def test_studio_ui_renders_operational_metrics_center():
    response = TestClient(app).get("/studio/ui")
    assert response.status_code == 200
    assert 'aria-label="AI Observability Dashboard"' in response.text
    assert 'id="mRequests"' in response.text
    assert 'id="mRps"' in response.text
    assert 'id="mErrorRate"' in response.text
    assert 'id="mP95"' in response.text
    assert 'id="aiPipeline"' in response.text
    assert 'id="chatCapacity"' in response.text
    assert 'id="embeddingCapacity"' in response.text
    assert 'id="groundednessCapacity"' in response.text
    assert 'id="aiBreakers"' in response.text
    assert 'id="retryRecovered"' in response.text
    assert "AI OPERATIONS DASHBOARD" in response.text
    assert 'fetch("/studio/metrics"' in response.text
    assert 'setInterval(loadMetrics,30000)' in response.text
