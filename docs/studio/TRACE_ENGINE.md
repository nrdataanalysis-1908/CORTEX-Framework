# CORTEX Trace Engine — Foundation

## Objective

Establish vendor-neutral distributed tracing before building the CORTEX Studio
interface. The trace contract uses OpenTelemetry so LangGraph, LangChain,
FastAPI, database clients, and future workers can share trace context.

## Current implementation

- FastAPI server spans are created through OpenTelemetry instrumentation.
- HTTPX client spans capture outbound HTTP operations without recording request
  or response bodies by default.
- Psycopg instrumentation creates database client spans.
- Semantic CORTEX spans distinguish `cortex.rag.ingest`,
  `cortex.rag.embedding`, `cortex.rag.answer`, `cortex.rag.retrieval`,
  `cortex.rag.generation`, and `cortex.rag.groundedness` operations.
- Explicit attributes are limited to bounded operational metadata such as item
  counts, evidence sufficiency, and operation status; function arguments are
  never copied into spans.
- W3C Trace Context can be injected into transport carriers and attached by
  downstream workers with `inject_trace_context`,
  `attach_trace_context`, and `detach_trace_context`.
- The propagation helper uses the W3C trace-context propagator explicitly;
  it does not propagate baggage or application payloads.
- Resource attributes identify the service as `cortex-rag` and expose the
  running API version.
- Export is opt-in. Set `OTEL_EXPORTER_OTLP_ENDPOINT` to an OTLP/HTTP
  collector base URL, or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to its
  explicit traces endpoint (normally ending in `/v1/traces`).

Example:

```dotenv
OTEL_SERVICE_NAME=cortex-rag
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318
```

Without an endpoint, instrumentation creates SDK spans but does not persist or
export them.

## W3C context across process boundaries

Before dispatching work to a queue or another service, call
`inject_trace_context(carrier)` and send the returned carrier with the task.
At the receiving side, call `attach_trace_context(carrier)`, execute the
operation, and always call `detach_trace_context(token)` in a `finally`
block. This restores the previous execution context and prevents trace context
from leaking between reused worker threads.

The helpers currently propagate only `traceparent` and `tracestate`.
They intentionally do not forward baggage, prompts, document contents,
credentials, or request bodies. Do not treat trace context as authentication
or authorization.

## Data protection

Semantic spans do not capture prompts, document contents, filenames, API keys,
or HTTP bodies. The tracing decorator records operation names only; attributes
are added explicitly from bounded operational values. Any future attributes
require review for cardinality, privacy, and retention implications.

Avoid enabling header/body capture in instrumentation configuration. Trace
attributes must remain operational metadata; user content and secrets require
explicit redaction and a separate data-retention policy before collection.

## Next increments

1. Add LangGraph/LangChain adapters that preserve W3C trace context.
2. Extend Studio with trace search, run timeline, graph inspection, and replay UI.
3. Define production-grade multi-tenant authorization and retention policies.

## Scope boundary

This foundation is not a LangSmith replacement yet. It supplies standardized
instrumentation, not a complete trace query API, agent graph editor, or replay
engine. Those capabilities will be delivered incrementally and validated
independently.


## Isolated PDF worker propagation

PDF extraction runs in a separate Python process. The API injects the active
W3C context into the bounded worker metadata header; the child process attaches
that remote context before creating the `cortex.pdf.extract` span. The worker
uses its own `cortex-pdf-worker` resource identity and OTLP exporter, then
flushes and shuts down its provider before exiting.

Only `traceparent` and `tracestate` are propagated. The PDF bytes remain on
stdin and are never copied into trace attributes. The worker records only
bounded operational metadata such as input byte count and extracted character
count. If OTLP export is not configured, the worker still executes safely but
does not export spans.
