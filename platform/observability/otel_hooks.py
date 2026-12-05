"""Thin OpenTelemetry hooks for the gateway request path."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator, Mapping

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import Span
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

# Gateway-owned provider; never installed globally so tests and apps can swap it freely.
_provider: TracerProvider | None = None
_PROPAGATOR = TraceContextTextMapPropagator()


def configure_tracing(exporter: SpanExporter | None = None) -> TracerProvider | None:
    """Install (or clear) the gateway's tracer provider.

    An explicit exporter is exported synchronously (tests). Otherwise the env decides:
    OTEL_EXPORTER_OTLP_ENDPOINT -> OTLP/HTTP, ATLAS_OTEL_CONSOLE=1 -> stdout, else tracing is off.
    Reconfiguring shuts down the previous provider so batch processors do not leak.
    """
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None
    if exporter is not None:
        processor = SimpleSpanProcessor(exporter)
    elif os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        processor = BatchSpanProcessor(OTLPSpanExporter())
    elif os.environ.get("ATLAS_OTEL_CONSOLE") == "1":
        processor = BatchSpanProcessor(ConsoleSpanExporter())
    else:
        return None
    provider = TracerProvider()
    provider.add_span_processor(processor)
    _provider = provider
    return provider


def shutdown_tracing() -> None:
    """Flush and stop the gateway provider. Safe to call more than once."""
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None


def extract_parent_context(headers: Mapping[str, str]) -> Context | None:
    """Extract a W3C traceparent from incoming headers, if present and valid."""
    traceparent = headers.get("traceparent")
    if not traceparent:
        return None
    carrier = {"traceparent": traceparent}
    trace_state = headers.get("tracestate")
    if trace_state:
        carrier["tracestate"] = trace_state
    extracted = _PROPAGATOR.extract(carrier)
    parent = trace.get_current_span(extracted)
    return extracted if parent.get_span_context().is_valid else None


def begin_chat_span(
    *,
    tenant_id: str | None = None,
    strategy: str | None = None,
    model: str | None = None,
    parent_context: Context | None = None,
) -> Span:
    """Start a span the caller must end (needed so streams outlive the handler)."""
    tracer = (_provider or trace.get_tracer_provider()).get_tracer("atlas.gateway")
    span = tracer.start_span("atlas.chat_completions", context=parent_context)
    span.set_attribute("gen_ai.operation.name", "chat")
    if tenant_id:
        span.set_attribute("atlas.tenant_id", tenant_id)
    if strategy:
        span.set_attribute("atlas.strategy", strategy)
    if model:
        span.set_attribute("gen_ai.request.model", model)
    return span


def set_gen_ai_response(
    span: Span,
    *,
    model: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
) -> None:
    if model:
        span.set_attribute("gen_ai.response.model", model)
    if prompt_tokens is not None:
        span.set_attribute("gen_ai.usage.input_tokens", prompt_tokens)
    if completion_tokens is not None:
        span.set_attribute("gen_ai.usage.output_tokens", completion_tokens)


@contextmanager
def start_chat_span(
    *,
    tenant_id: str | None = None,
    strategy: str | None = None,
    model: str | None = None,
    parent_context: Context | None = None,
) -> Iterator[Span]:
    span = begin_chat_span(
        tenant_id=tenant_id,
        strategy=strategy,
        model=model,
        parent_context=parent_context,
    )
    with trace.use_span(span, end_on_exit=True):
        yield span
