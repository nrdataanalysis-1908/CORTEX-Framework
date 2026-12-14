import json
import logging

from app.log_export import _sanitized_record


def test_otlp_log_record_is_allowlisted_and_drops_exception_payloads():
    record = logging.LogRecord(
        "cortex.request", logging.ERROR, __file__, 1, "upstream_failed", (),
        (ValueError("sensitive exception text"),), "test",
    )
    record.trace_id = "0123456789abcdef0123456789abcdef"
    record.span_id = "0123456789abcdef"
    record.operation = "embedding"
    record.secret = "must-not-export"

    sanitized = _sanitized_record(record)
    payload = json.loads(sanitized.getMessage())

    assert payload["event"] == "upstream_failed"
    assert payload["trace_id"] == record.trace_id
    assert payload["span_id"] == record.span_id
    assert payload["operation"] == "embedding"
    assert "secret" not in payload
    assert "sensitive exception text" not in sanitized.getMessage()
    assert sanitized.exc_info is None
    assert sanitized.exc_text is None
    assert sanitized.stack_info is None
