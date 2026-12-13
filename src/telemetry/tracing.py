"""Opt-in, content-free spans for routing and observed outcomes."""
import os
from contextlib import asynccontextmanager, contextmanager

from opentelemetry import trace


@asynccontextmanager
async def tracing_lifespan(app):
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if not endpoint or os.getenv("OTEL_SDK_DISABLED", "").lower() == "true":
        yield
        return

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({
            "service.name": os.getenv("OTEL_SERVICE_NAME") or "ai-workload-intelligence",
        }),
        shutdown_on_exit=False,
    )
    try:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        app.state.routing_tracer = provider.get_tracer(__name__)
        yield
    finally:
        app.state.routing_tracer = None
        provider.shutdown()


@contextmanager
def operation(app, name):
    tracer = getattr(app.state, "routing_tracer", None)
    if tracer is None:
        yield trace.INVALID_SPAN
        return

    # Exception messages and stack traces can include caller-supplied content.
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except Exception:
            span.set_status(trace.StatusCode.ERROR)
            raise
