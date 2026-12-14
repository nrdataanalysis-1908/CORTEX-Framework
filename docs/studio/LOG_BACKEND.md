# CORTEX Log Backend

## Components

- The API exports only the `cortex.request` operational logger through the OpenTelemetry Logs SDK.
- The OTLP log handler copies records and emits a bounded JSON body containing an event name and allowlisted operational fields only.
- Exception objects, exception messages, stack traces, arbitrary extra attributes, prompts, document contents, and credentials are excluded from the OTLP log record.
- The OpenTelemetry Collector receives OTLP logs and forwards them to Loki through Loki's native OTLP HTTP endpoint.
- Grafana is provisioned with the `CORTEX Loki` data source alongside Tempo.

## Local access

- Loki readiness: http://localhost:3100/ready
- Grafana: http://localhost:3000
- Grafana Explore: select `CORTEX Loki` and query `{service_name="cortex-rag"}`.
- Trace correlation: `{service_name="cortex-rag"} | json | trace_id="<trace-id>"`.

Loki is published on localhost only and has authentication disabled for this single-node local stack. Do not expose it to an untrusted network. The Studio log-query API is protected by the same API key as the trace explorer.

## Retention and durability

Loki uses local filesystem storage on the `cortex_loki_data` Docker volume with a 72-hour retention policy. This is a single-node development/evaluation configuration, not a production high-availability design. Back up the volume if log history matters. Production deployments require authenticated access, TLS, network isolation, durable object storage, and explicit retention/deletion policy.

## Correlation and privacy

Request and upstream retry events carry `trace_id` and `span_id` when an active OpenTelemetry context exists. The Studio API filters returned log fields through an explicit allowlist and never returns raw Loki log lines or arbitrary structured metadata.

Only the `cortex.request` logger is exported in this increment. Application stdout logging remains available independently. Without an OTLP endpoint, log export is disabled.
