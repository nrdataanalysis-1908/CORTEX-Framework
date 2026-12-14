"""Read-only, privacy-filtered trace inspection API for CORTEX Studio."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.config import settings
from app.security import require_api_key

router = APIRouter(
    prefix="/studio",
    tags=["CORTEX Studio"],
    dependencies=[Depends(require_api_key)],
)

_TRACE_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def _loki_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="O mecanismo de logs está temporariamente indisponível.",
    )


def _tempo_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="O mecanismo de traces está temporariamente indisponível.",
    )


async def _tempo_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(
            base_url=settings.cortex_tempo_url.rstrip("/"),
            timeout=settings.cortex_tempo_timeout_seconds,
        ) as client:
            response = await client.get(path, params=params)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise _tempo_unavailable() from exc
    if not isinstance(payload, dict):
        raise _tempo_unavailable()
    return payload


async def _loki_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(
            base_url=settings.cortex_loki_url.rstrip("/"),
            timeout=settings.cortex_loki_timeout_seconds,
        ) as client:
            response = await client.get(path, params=params)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise _loki_unavailable() from exc
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise _loki_unavailable()
    return payload


def _safe_loki_log(timestamp_ns: Any, line: Any, expected_trace_id: str) -> dict[str, Any] | None:
    if not isinstance(timestamp_ns, str) or not timestamp_ns.isdigit():
        return None
    if not isinstance(line, str) or len(line) > 4096:
        return None
    try:
        item = json.loads(line)
    except ValueError:
        return None
    if not isinstance(item, dict) or item.get("trace_id") != expected_trace_id:
        return None

    def safe_text(key: str, limit: int) -> str | None:
        value = item.get(key)
        return value[:limit] if isinstance(value, str) else None

    result: dict[str, Any] = {
        "timestamp_unix_nano": timestamp_ns,
        "event": safe_text("event", 128),
        "level": safe_text("level", 16),
        "logger": safe_text("logger", 80),
        "trace_id": expected_trace_id,
        "span_id": safe_text("span_id", 16),
        "request_id": safe_text("request_id", 128),
        "method": safe_text("method", 16),
        "path": safe_text("path", 256),
        "operation": safe_text("operation", 128),
    }
    for key in ("status_code", "attempt", "attempts"):
        value = item.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            result[key] = value
    for key in ("duration_ms", "delay_seconds"):
        value = item.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result[key] = value
    return result


def _attributes(items: Any) -> dict[str, Any]:
    """Convert OTLP attributes to a small lookup without returning them to clients."""
    if not isinstance(items, list):
        return {}
    result: dict[str, Any] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            continue
        value = item.get("value")
        if isinstance(value, dict):
            value = next(iter(value.values()), None)
        result[item["key"]] = value
    return result


def _safe_trace_summary(item: dict[str, Any]) -> dict[str, Any] | None:
    trace_id = item.get("traceID") or item.get("traceId")
    if not isinstance(trace_id, str) or not _TRACE_ID_RE.fullmatch(trace_id):
        return None
    return {
        "trace_id": trace_id,
        "root_service_name": item.get("rootServiceName"),
        "root_trace_name": item.get("rootTraceName"),
        "start_time_unix_nano": item.get("startTimeUnixNano"),
        "duration_ms": item.get("durationMs"),
        "span_count": item.get("spanCount"),
        "status": item.get("status"),
    }


def _add_span_depths(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate spans with bounded parent depth; malformed cycles become roots."""
    by_id = {
        item["span_id"]: item["parent_span_id"]
        for item in spans
        if isinstance(item.get("span_id"), str) and item["span_id"]
    }
    for item in spans:
        current = item.get("parent_span_id")
        visited = {item.get("span_id")}
        depth = 0
        while isinstance(current, str) and current in by_id:
            if current in visited:
                depth = 0
                break
            visited.add(current)
            depth += 1
            current = by_id[current]
        item["depth"] = min(depth, 32)
    return spans


def _flatten_spans(payload: dict[str, Any], trace_id: str) -> list[dict[str, Any]]:
    batches = payload.get("batches", [])
    if not isinstance(batches, list):
        return []
    spans: list[dict[str, Any]] = []
    for batch in batches:
        if not isinstance(batch, dict):
            continue
        resource = _attributes(batch.get("resource", {}).get("attributes", []))
        service_name = resource.get("service.name")
        for scope in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
            if not isinstance(scope, dict):
                continue
            for span in scope.get("spans", []):
                if not isinstance(span, dict):
                    continue
                start = span.get("startTimeUnixNano")
                end = span.get("endTimeUnixNano")
                try:
                    duration_ms = max(0.0, (int(end) - int(start)) / 1_000_000)
                except (TypeError, ValueError):
                    duration_ms = None
                status = span.get("status")
                spans.append({
                    "trace_id": trace_id,
                    "span_id": span.get("spanId"),
                    "parent_span_id": span.get("parentSpanId") or None,
                    "name": span.get("name"),
                    "service_name": service_name,
                    "start_time_unix_nano": start,
                    "duration_ms": duration_ms,
                    "status_code": status.get("code") if isinstance(status, dict) else None,
                })
    spans.sort(key=lambda item: int(item["start_time_unix_nano"] or 0))

    _add_span_depths(spans)
    return spans


@router.get("/traces")
async def list_traces(
    limit: int = Query(default=50, ge=1, le=200),
    lookback_seconds: int = Query(default=86_400, ge=60, le=604_800),
) -> dict[str, Any]:
    """List recent traces; only allowlisted metadata is returned."""
    end = int(time.time())
    payload = await _tempo_get(
        "/api/search",
        params={"limit": limit, "start": end - lookback_seconds, "end": end},
    )
    items = payload.get("traces", [])
    if not isinstance(items, list):
        raise _tempo_unavailable()
    traces = [
        summary
        for item in items
        if isinstance(item, dict)
        for summary in [_safe_trace_summary(item)]
        if summary is not None
    ]
    return {"traces": traces, "count": len(traces), "lookback_seconds": lookback_seconds}


@router.get("/traces/{trace_id}")
async def get_trace(trace_id: str) -> dict[str, Any]:
    """Return a sanitized span timeline without span attributes or event payloads."""
    if not _TRACE_ID_RE.fullmatch(trace_id):
        raise HTTPException(status_code=422, detail="Identificador de trace inválido.")
    payload = await _tempo_get(f"/api/traces/{trace_id}")
    spans = _flatten_spans(payload, trace_id)
    if not spans:
        raise HTTPException(status_code=404, detail="Trace não encontrado ou sem spans.")
    return {"trace_id": trace_id, "spans": spans, "span_count": len(spans)}


@router.get("/traces/{trace_id}/logs")
async def get_trace_logs(
    trace_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    lookback_seconds: int = Query(default=86_400, ge=60, le=604_800),
) -> dict[str, Any]:
    """Return allowlisted structured log events correlated to a validated trace ID."""
    if not _TRACE_ID_RE.fullmatch(trace_id):
        raise HTTPException(status_code=422, detail="Identificador de trace inválido.")
    end_ns = time.time_ns()
    start_ns = end_ns - lookback_seconds * 1_000_000_000
    query = '{service_name=~".+"} | json | trace_id="' + trace_id + '"'
    payload = await _loki_get(
        "/loki/api/v1/query_range",
        params={
            "query": query,
            "start": str(start_ns),
            "end": str(end_ns),
            "limit": limit,
            "direction": "BACKWARD",
        },
    )
    data = payload.get("data")
    streams = data.get("result", []) if isinstance(data, dict) else []
    if not isinstance(streams, list):
        raise _loki_unavailable()

    logs: list[dict[str, Any]] = []
    for stream in streams:
        if not isinstance(stream, dict) or not isinstance(stream.get("values"), list):
            continue
        for value in stream["values"]:
            if not isinstance(value, list) or len(value) < 2:
                continue
            item = _safe_loki_log(value[0], value[1], trace_id)
            if item is not None:
                logs.append(item)
    logs.sort(key=lambda item: item["timestamp_unix_nano"], reverse=True)
    return {
        "trace_id": trace_id,
        "logs": logs[:limit],
        "count": min(len(logs), limit),
        "lookback_seconds": lookback_seconds,
    }
