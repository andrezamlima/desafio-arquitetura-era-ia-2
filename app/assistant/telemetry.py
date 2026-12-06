"""Traces da aplicação, exportados por OTLP/HTTP para o OpenTelemetry Collector (ADR 0005).

Política de captura de conteúdo, decidida num ponto só (config.CAPTURE_CONTENT, derivado de APP_ENV):
- production (ou qualquer valor desconhecido): nenhum conteúdo no trace: nem pergunta, nem mensagens
  enviadas ao modelo, nem resposta. Só metadados (empresa, origem, modelo, tokens, ids de documentos).
- development: as mensagens enviadas ao modelo (system e user), a pergunta e a resposta vão para o
  trace, para o suporte investigar.
Em qualquer ambiente, o Collector redige CPF e salário antes de exportar.
"""

import json

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config


def setup() -> None:
    resource = Resource.create({"service.name": config.OTEL_SERVICE_NAME,
                                "deployment.environment.name": config.APP_ENV})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)


tracer = trace.get_tracer("assistant")


def set_content(span: trace.Span, key: str, value) -> None:
    """Único caminho para pôr conteúdo (texto de pergunta, prompt, resposta) num span."""
    if not config.CAPTURE_CONTENT:
        return
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    span.set_attribute(key, value)
