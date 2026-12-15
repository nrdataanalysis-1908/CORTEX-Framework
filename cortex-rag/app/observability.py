import logging
import threading
import time
from collections import deque

logger = logging.getLogger("cortex.request")
_lock = threading.Lock()
_request_count = 0
_error_count = 0
_retry_attempt_count = 0
_retry_recovered_count = 0
_retry_exhausted_count = 0
_retry_permanent_failure_count = 0
_recent_durations_ms = deque(maxlen=10_000)
_recent_requests = deque(maxlen=10_000)
_WINDOW_SECONDS = 300.0
_ai_lock = threading.Lock()
_ai_metrics = {}


def record_request(
    method: str,
    path: str,
    status_code: int,
    duration_ms: float,
    request_id: str,
) -> None:
    global _request_count, _error_count
    recorded_at = time.monotonic()
    with _lock:
        _request_count += 1
        if status_code >= 500:
            _error_count += 1
        _recent_durations_ms.append(duration_ms)
        _recent_requests.append((recorded_at, status_code, duration_ms))

    logger.info(
        "http_request",
        extra={
            "method": method,
            "path": path,
            "status_code": status_code,
            "duration_ms": round(duration_ms, 3),
            "request_id": request_id,
        },
    )


def record_retry_attempt(operation: str, attempt: int, delay_seconds: float) -> None:
    global _retry_attempt_count
    with _lock:
        _retry_attempt_count += 1
    logger.warning(
        "upstream_retry",
        extra={"operation": operation, "attempt": attempt, "delay_seconds": round(delay_seconds, 4)},
    )


def record_retry_recovered(operation: str, attempts: int) -> None:
    global _retry_recovered_count
    with _lock:
        _retry_recovered_count += 1
    logger.info("upstream_retry_recovered", extra={"operation": operation, "attempts": attempts})


def record_retry_exhausted(operation: str, attempts: int) -> None:
    global _retry_exhausted_count
    with _lock:
        _retry_exhausted_count += 1
    logger.error("upstream_retry_exhausted", extra={"operation": operation, "attempts": attempts})


def record_permanent_failure(operation: str) -> None:
    global _retry_permanent_failure_count
    with _lock:
        _retry_permanent_failure_count += 1
    logger.error("upstream_permanent_failure", extra={"operation": operation})


def metrics_snapshot() -> dict:
    now = time.monotonic()
    with _lock:
        durations = sorted(_recent_durations_ms)
        request_count = _request_count
        error_count = _error_count
        recent = [
            sample for sample in _recent_requests
            if now - sample[0] <= _WINDOW_SECONDS
        ]
        retry_metrics = {
            "attempt_count": _retry_attempt_count,
            "recovered_count": _retry_recovered_count,
            "exhausted_count": _retry_exhausted_count,
            "permanent_failure_count": _retry_permanent_failure_count,
        }

    def percentile(values: list[float], quantile: float) -> float | None:
        if not values:
            return None
        index = max(0, min(len(values) - 1, int((len(values) * quantile) + 0.999999) - 1))
        return round(values[index], 3)

    recent_durations = sorted(sample[2] for sample in recent)
    recent_errors = sum(1 for _, status, _ in recent if status >= 500)
    if recent:
        observed_window_seconds = min(
            _WINDOW_SECONDS,
            max(1.0, now - recent[0][0]),
        )
    else:
        observed_window_seconds = 0.0

    from app.resilience import (
        chat_bulkhead,
        embedding_bulkhead,
        groundedness_bulkhead,
        groundedness_circuit_breaker,
        upstream_circuit_breaker,
    )

    return {
        "scope": "process_local",
        "request_count": request_count,
        "server_error_count": error_count,
        "server_error_rate": round(error_count / request_count, 4) if request_count else 0.0,
        "latency_ms": {
            "sample_count": len(durations),
            "p50": percentile(durations, 0.50),
            "p95": percentile(durations, 0.95),
            "p99": percentile(durations, 0.99),
        },
        "window_5m": {
            "window_seconds": int(_WINDOW_SECONDS),
            "observed_window_seconds": round(observed_window_seconds, 3),
            "request_count": len(recent),
            "server_error_count": recent_errors,
            "server_error_rate": round(recent_errors / len(recent), 4) if recent else 0.0,
            "requests_per_second": round(len(recent) / observed_window_seconds, 4) if observed_window_seconds else 0.0,
            "latency_ms": {
                "sample_count": len(recent_durations),
                "p50": percentile(recent_durations, 0.50),
                "p95": percentile(recent_durations, 0.95),
                "p99": percentile(recent_durations, 0.99),
            },
        },
        "ai_metrics": ai_metrics_snapshot(),
        "upstream_retries": retry_metrics,
        "upstream_circuit_breaker": upstream_circuit_breaker.snapshot(),
        "upstream_bulkheads": {
            "embeddings": embedding_bulkhead.snapshot(),
            "chat": chat_bulkhead.snapshot(),
        },
        "groundedness_evaluator": {
            "circuit_breaker": groundedness_circuit_breaker.snapshot(),
            "bulkhead": groundedness_bulkhead.snapshot(),
        },
        "note": "Métricas em memória do processo; reiniciam com a aplicação e não substituem monitoramento distribuído.",
    }


_AI_OPERATIONS = {
    "embeddings.create",
    "chat.completions.create",
    "chat.completions.groundedness",
}


def record_ai_call(
    operation: str,
    model: str,
    duration_ms: float,
    *,
    response=None,
    failed: bool = False,
) -> None:
    """Record bounded AI request telemetry; never retain prompts or completions."""
    if operation not in _AI_OPERATIONS:
        return
    usage = getattr(response, "usage", None)
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
    # Some embedding SDK responses expose prompt_tokens and total_tokens only.
    key = (operation, model[:80])
    with _ai_lock:
        item = _ai_metrics.setdefault(key, {
            "request_count": 0, "error_count": 0, "duration_total_ms": 0.0,
            "duration_max_ms": 0.0, "prompt_tokens": 0,
            "completion_tokens": 0, "total_tokens": 0,
            "usage_sample_count": 0,
        })
        item["request_count"] += 1
        item["error_count"] += int(failed)
        item["duration_total_ms"] += max(0.0, duration_ms)
        item["duration_max_ms"] = max(item["duration_max_ms"], max(0.0, duration_ms))
        item["prompt_tokens"] += max(0, prompt_tokens)
        item["completion_tokens"] += max(0, completion_tokens)
        item["total_tokens"] += max(0, total_tokens)
        item["usage_sample_count"] += int(usage is not None)


def ai_metrics_snapshot() -> list[dict]:
    """Return aggregate model/operation telemetry without request-level data."""
    with _ai_lock:
        return [
            {
                "operation": operation,
                "model": model,
                **{
                    key: round(value, 3) if key in {"duration_total_ms", "duration_max_ms"} else value
                    for key, value in metrics.items()
                },
                "average_duration_ms": round(
                    metrics["duration_total_ms"] / metrics["request_count"], 3
                ) if metrics["request_count"] else 0.0,
            }
            for (operation, model), metrics in sorted(_ai_metrics.items())
        ]
