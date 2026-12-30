"""L6 观测：网关真实 HTTP 指标与 OTLP 追踪接线（docs/08 §L6）。

本模块只做两件事，且都对应真实运行读数：
1. 指标：OpenTelemetry HTTP server 指标经 PrometheusMetricReader 落到本进程专属
   CollectorRegistry，由网关自己的 ``/metrics`` 暴露，供 Prometheus 抓取；
2. 追踪：每个 HTTP 请求一个 server span，经 OTLP/HTTP 发送到本机采集器
   （``HUIJI_OBS_OTLP_TRACES_ENDPOINT``，必须含 ``/v1/traces``），未配置端点时不导出。

隐私硬约束（与 integrations/obs_opentelemetry/collector.yaml 的白名单一致）：
- 指标属性用 View 白名单，只保留路由模板、方法、状态码、协议版本与 scheme；
- span 名与 ``http.route`` 只用路由模板（如 ``/api/workshop/drafts/{draft_id}``），
  绝不回退到具体请求路径；
- 导出前再过一道属性白名单：只留 ``http.route``、``http.request.method``、
  ``http.response.status_code`` 与 ``huiji.*``，丢弃具体路径、查询串、主机、端口、
  客户端地址、User-Agent、事件、链接与状态描述文本。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.view import View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.semconv.attributes.http_attributes import HTTP_ROUTE
from opentelemetry.trace import Status
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    GCCollector,
    PlatformCollector,
    generate_latest,
)
from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match, Route

SERVICE_NAME = "huiji-gateway"
SUBJECT_ID = "self:huiji"
METRICS_PATH = "/metrics"
OTEL_SEMCONV_ENV = "OTEL_SEMCONV_STABILITY_OPT_IN"
SEMCONV_MODE = "http"
OTLP_TRACES_ENV = "HUIJI_OBS_OTLP_TRACES_ENDPOINT"

# 指标属性白名单：只放行路由模板/方法/状态码/协议版本/scheme，其余（含主机名、端口、
# 完整 target、peer 地址）一律由 View 丢弃。
METRIC_ATTRIBUTE_KEYS = frozenset(
    {
        "http.request.method",
        "http.response.status_code",
        "http.route",
        "url.scheme",
        "network.protocol.version",
    }
)
# span 属性白名单：与采集器 transform/span_whitelist 的允许集合一致。
SPAN_ATTRIBUTE_KEYS = frozenset(
    {
        "http.route",
        "http.request.method",
        "http.response.status_code",
        "http.method",
        "http.status_code",
    }
)
SPAN_ATTRIBUTE_PREFIX = "huiji."
# 新语义约定（OTEL_SEMCONV_STABILITY_OPT_IN=http）下的 HTTP server 指标名。
METRIC_INSTRUMENTS = (
    "http.server.request.duration",
    "http.server.response.body.size",
    "http.server.request.body.size",
    "http.server.active_requests",
)


def _span_details(scope: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """用路由模板命名 span 并写 http.route；未命中路由时只用方法名。

    只接受路由模板（``path``/``path_format``），绝不回退到 ``scope["path"]``，
    否则具体草案 ID 会进 span 名。
    """
    route: str | None = None
    app = scope.get("app")
    for candidate in getattr(app, "routes", ()) or ():
        match, _ = candidate.matches(scope)
        template = getattr(candidate, "path_format", None) or getattr(candidate, "path", None)
        if not isinstance(template, str) or not template:
            continue
        if match == Match.FULL:
            route = template
            break
        if match == Match.PARTIAL and route is None:
            route = template
    method = str(scope.get("method") or "")
    attributes: dict[str, Any] = {}
    if route:
        attributes[HTTP_ROUTE] = route
    if method and route:
        return f"{method} {route}", attributes
    return (route or method), attributes


def _server_request_hook(subject_id: str):
    def hook(span, _scope) -> None:
        if span is not None and span.is_recording():
            span.set_attribute("huiji.subject_id", subject_id)

    return hook


def _span_attribute_allowed(key: str) -> bool:
    return key in SPAN_ATTRIBUTE_KEYS or key.startswith(SPAN_ATTRIBUTE_PREFIX)


def _redacted_span(span: ReadableSpan) -> ReadableSpan:
    """按白名单重建 span：丢掉具体路径、查询串、主机/端口/peer、UA、事件、链接与状态描述。"""
    attributes = {
        key: value
        for key, value in dict(span.attributes or {}).items()
        if _span_attribute_allowed(key)
    }
    return ReadableSpan(
        name=span.name,
        context=span.get_span_context(),
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=(),
        links=(),
        kind=span.kind,
        instrumentation_info=span.instrumentation_info,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
        _type=getattr(span, "_type", None),
    )


class RedactingSpanExporter(SpanExporter):
    """在真正导出前对每个 span 做属性白名单；委托给被包装的导出器。"""

    def __init__(self, delegate: SpanExporter) -> None:
        self._delegate = delegate

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._delegate.export([_redacted_span(span) for span in spans])

    def shutdown(self) -> None:
        self._delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._delegate.force_flush(timeout_millis)


@dataclass
class GatewayObservability:
    """一次 create_app 的观测接线；每个 app 独立 registry/provider，避免重复注册。"""

    service_name: str = SERVICE_NAME
    subject_id: str = SUBJECT_ID
    otlp_traces_endpoint: str | None = None
    span_exporter: SpanExporter | None = None
    excluded_urls: str = METRICS_PATH
    registry: CollectorRegistry = field(default_factory=CollectorRegistry)
    _meter_provider: MeterProvider | None = field(default=None, init=False, repr=False)
    _tracer_provider: TracerProvider | None = field(default=None, init=False, repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "GatewayObservability":
        source = os.environ if env is None else env
        endpoint = (source.get(OTLP_TRACES_ENV) or "").strip() or None
        return cls(otlp_traces_endpoint=endpoint)

    def providers(self) -> tuple[MeterProvider, TracerProvider]:
        if self._meter_provider is None or self._tracer_provider is None:
            # 语义约定开关在进程内只读一次，必须在中间件实例化之前设好。
            os.environ.setdefault(OTEL_SEMCONV_ENV, SEMCONV_MODE)
            GCCollector(registry=self.registry)
            PlatformCollector(registry=self.registry)
            reader = PrometheusMetricReader(registry=self.registry)
            resource = Resource.create(
                {"service.name": self.service_name, "huiji.subject_id": self.subject_id}
            )
            views = [
                View(instrument_name=name, attribute_keys=set(METRIC_ATTRIBUTE_KEYS))
                for name in METRIC_INSTRUMENTS
            ]
            self._meter_provider = MeterProvider(
                resource=resource, metric_readers=[reader], views=views
            )
            tracer_provider = TracerProvider(resource=resource)
            delegate: SpanExporter | None = self.span_exporter
            if delegate is None and self.otlp_traces_endpoint:
                delegate = OTLPSpanExporter(endpoint=self.otlp_traces_endpoint)
            if delegate is not None:
                redacting = RedactingSpanExporter(delegate)
                if self.span_exporter is not None:
                    tracer_provider.add_span_processor(SimpleSpanProcessor(redacting))
                else:
                    tracer_provider.add_span_processor(BatchSpanProcessor(redacting))
            self._tracer_provider = tracer_provider
        return self._meter_provider, self._tracer_provider

    async def metrics_endpoint(self, _request: Request) -> Response:
        return Response(generate_latest(self.registry), media_type=CONTENT_TYPE_LATEST)

    def route(self) -> Route:
        return Route(METRICS_PATH, self.metrics_endpoint, methods=["GET"])

    def instrument(self, app: FastAPI) -> None:
        meter_provider, tracer_provider = self.providers()
        app.add_middleware(
            OpenTelemetryMiddleware,
            excluded_urls=self.excluded_urls,
            default_span_details=_span_details,
            server_request_hook=_server_request_hook(self.subject_id),
            tracer_provider=tracer_provider,
            meter_provider=meter_provider,
            exclude_spans=["receive", "send"],
        )

    def describe(self) -> dict[str, Any]:
        return {
            "service_name": self.service_name,
            "subject_id": self.subject_id,
            "metrics_path": METRICS_PATH,
            "semconv": os.environ.get(OTEL_SEMCONV_ENV, SEMCONV_MODE),
            "metric_attribute_keys": sorted(METRIC_ATTRIBUTE_KEYS),
            "span_attribute_keys": sorted(SPAN_ATTRIBUTE_KEYS) + [SPAN_ATTRIBUTE_PREFIX + "*"],
            "traces_export": "injected-exporter"
            if self.span_exporter is not None
            else ("otlp-http" if self.otlp_traces_endpoint else "disabled"),
            "otlp_traces_endpoint": self.otlp_traces_endpoint,
            "excluded_urls": self.excluded_urls,
        }
