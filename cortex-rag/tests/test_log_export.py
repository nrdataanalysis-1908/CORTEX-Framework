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


def test_otlp_handler_emits_only_sanitized_body_and_allowlisted_attributes():
    from app.log_export import _SanitizedOTLPHandler

    class FakeLogger:
        emitted = None

        def emit(self, **kwargs):
            self.emitted = kwargs

    class FakeProvider:
        logger = FakeLogger()

        def get_logger(self, name):
            assert name == "cortex.request"
            return self.logger

    provider = FakeProvider()
    handler = _SanitizedOTLPHandler(logger_provider=provider)
    record = logging.LogRecord(
        "cortex.request", logging.INFO, __file__, 1, "http_request", (), None, "test"
    )
    record.trace_id = "0123456789abcdef0123456789abcdef"
    record.span_id = "0123456789abcdef"
    record.path = "/health"
    record.secret = "must-not-export"

    handler.emit(record)

    payload = json.loads(provider.logger.emitted["body"])
    assert payload["event"] == "http_request"
    assert provider.logger.emitted["attributes"]["trace_id"] == record.trace_id
    assert provider.logger.emitted["attributes"]["span_id"] == record.span_id
    assert "secret" not in provider.logger.emitted["attributes"]
