"""Prometheus metrics for the lab master (docs/MONITORING.md).

Off unless MASTER_METRICS_PORT is set. The listener binds MASTER_METRICS_HOST (127.0.0.1 by
default: a scraper on the master itself, or the load test) and answers only the bearer token
MASTER_METRICS_TOKEN. The lab network is otherwise closed (brief §4): never point this at the
students' interface. Counts and timings only; nothing names a student.

The request middleware matches the distributor's (metrics.py there); the two apps share no web
package, so it is written out in both.
"""

import hmac
import time
from collections.abc import Iterable

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    GCCollector,
    Histogram,
    PlatformCollector,
    ProcessCollector,
    disable_created_metrics,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from master.controllers.backup import latest_backup_time
from master.controllers.ops import MasterOps
from master.enums import PcStatus
from master.runtime import Runtime

disable_created_metrics()  # no *_created series: nothing reads them
REGISTRY = CollectorRegistry()
ProcessCollector(registry=REGISTRY)
PlatformCollector(registry=REGISTRY)
GCCollector(registry=REGISTRY)

REQUESTS = Counter(
    "momtahan_http_requests",
    "HTTP requests answered, by listener, route template, method and status code.",
    ["listener", "route", "method", "status"],
    registry=REGISTRY,
)
LATENCY = Histogram(
    "momtahan_http_request_duration_seconds",
    "Time to answer an HTTP request, by listener and route template.",
    ["listener", "route", "method"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
    registry=REGISTRY,
)


def _route(scope: Scope) -> str:
    route = scope.get("route")
    if route is not None and hasattr(route, "path"):
        return str(route.path)
    return "/static" if str(scope.get("path", "")).startswith("/static/") else "unmatched"


class HttpMetrics:
    """Pure ASGI middleware: counts and times every HTTP request on one listener."""

    def __init__(self, app: ASGIApp, listener: str) -> None:
        self.app, self.listener = app, listener

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = 500

        async def send_and_note(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note)
        finally:
            route, method = _route(scope), scope["method"]
            REQUESTS.labels(self.listener, route, method, str(status)).inc()
            LATENCY.labels(self.listener, route, method).observe(time.perf_counter() - start)


class MasterCollector(Collector):
    """The master's state, read when Prometheus asks (database counts from the metrics loop)."""

    def __init__(self) -> None:
        self.runtime: Runtime | None = None
        self.ops: MasterOps | None = None

    def collect(self) -> Iterable[Metric]:
        rt = self.runtime
        if rt is None:
            return
        drift = GaugeMetricFamily(
            "momtahan_master_clock_drift_seconds",
            "System clock minus the master clock (negative: the system clock went back).",
        )
        drift.add_metric([], rt.clock.drift().total_seconds())
        yield drift
        pcs = GaugeMetricFamily("momtahan_master_pcs", "Lab PCs by status.", labels=["status"])
        for status in PcStatus:
            pcs.add_metric([status.value], sum(p.status is status for p in rt.lab.pcs.values()))
        yield pcs
        sync = GaugeMetricFamily(
            "momtahan_master_sync_ok", "1 if the last sync with the distributor worked."
        )
        sync.add_metric([], 0 if rt.sync.last_error else 1)
        yield sync
        if rt.sync.last_success_at is not None:
            synced = GaugeMetricFamily(
                "momtahan_master_last_sync_timestamp_seconds", "Last successful sync."
            )
            synced.add_metric([], rt.sync.last_success_at.timestamp())
            yield synced
        backup = latest_backup_time(rt.settings.backup_dir)
        if backup is not None:
            copied = GaugeMetricFamily(
                "momtahan_master_last_backup_timestamp_seconds", "Newest database backup."
            )
            copied.add_metric([], backup.timestamp())
            yield copied
        ops = self.ops
        if ops is None:
            return
        waves = GaugeMetricFamily("momtahan_master_running_waves", "Waves open or closing.")
        waves.add_metric([], ops.running_waves)
        yield waves
        students = GaugeMetricFamily(
            "momtahan_master_students", "Students in the running waves, by state.", labels=["state"]
        )
        for state, count in ops.sessions.items():
            students.add_metric([state.value], count)
        yield students
        outbox = GaugeMetricFamily(
            "momtahan_master_results_waiting",
            "Sealed results waiting for the distributor's receipt.",
        )
        outbox.add_metric([], ops.outbox_waiting)
        yield outbox


MASTER = MasterCollector()
REGISTRY.register(MASTER)


def metrics_app(token: str) -> Starlette:
    """GET /metrics with `Authorization: Bearer <token>`; everything else is 404."""
    expected = f"Bearer {token}".encode()

    async def metrics(request: Request) -> Response:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, expected):
            return PlainTextResponse("unauthorized", status_code=401)
        return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    return Starlette(routes=[Route("/metrics", metrics, methods=["GET"])])
