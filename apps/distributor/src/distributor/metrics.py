"""Prometheus metrics for distributor-web and distributor-sync (docs/MONITORING.md).

Each process serves its own metrics on a separate listener (DISTRIBUTOR_WEB_METRICS_PORT,
DISTRIBUTOR_SYNC_METRICS_PORT), bound to DISTRIBUTOR_METRICS_HOST (127.0.0.1 unless the scraper
sits elsewhere) and answering only a bearer token (DISTRIBUTOR_METRICS_TOKEN). Nothing on it
names a student or carries an exam secret: request counts and timings by route *template*
(never the raw path), process figures, and the operational snapshot from controllers.ops.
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

from distributor.controllers.ops import OpsSnapshot

disable_created_metrics()  # no *_created series: nothing reads them
REGISTRY = CollectorRegistry()
ProcessCollector(registry=REGISTRY)
PlatformCollector(registry=REGISTRY)
GCCollector(registry=REGISTRY)

REQUESTS = Counter(
    "momtahan_http_requests",
    "HTTP requests answered, by route template, method and status code.",
    ["route", "method", "status"],
    registry=REGISTRY,
)
LATENCY = Histogram(
    "momtahan_http_request_duration_seconds",
    "Time to answer an HTTP request, by route template.",
    ["route", "method"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
    registry=REGISTRY,
)


def _route(scope: Scope) -> str:
    """The matched route's template (/admin/exams/{exam_id}), so label values stay few."""
    route = scope.get("route")
    if route is not None and hasattr(route, "path"):
        return str(route.path)
    return "/static" if str(scope.get("path", "")).startswith("/static/") else "unmatched"


class HttpMetrics:
    """Pure ASGI middleware: counts and times every HTTP request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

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
            REQUESTS.labels(route, method, str(status)).inc()
            LATENCY.labels(route, method).observe(time.perf_counter() - start)


class OpsCollector(Collector):
    """Publishes the latest operational snapshot (distributor-web refreshes it)."""

    def __init__(self) -> None:
        self.snapshot: OpsSnapshot | None = None

    def collect(self) -> Iterable[Metric]:
        s = self.snapshot
        if s is None:
            return
        taken = GaugeMetricFamily(
            "momtahan_ops_snapshot_timestamp_seconds", "When these figures were read."
        )
        taken.add_metric([], s.taken_at.timestamp())
        yield taken
        enrolled = GaugeMetricFamily(
            "momtahan_lab_enrolled", "1 if the lab's master is enrolled.", labels=["lab"]
        )
        contact = GaugeMetricFamily(
            "momtahan_lab_last_contact_timestamp_seconds",
            "The lab master's latest accepted sync request.",
            labels=["lab"],
        )
        working = GaugeMetricFamily(
            "momtahan_lab_working_pcs", "PCs the master reports in use.", labels=["lab"]
        )
        pending = GaugeMetricFamily(
            "momtahan_lab_pending_pcs", "PCs waiting for approval on the master.", labels=["lab"]
        )
        for lab in s.labs:
            enrolled.add_metric([lab.lab_id], 1 if lab.enrolled else 0)
            if lab.last_contact is not None:
                contact.add_metric([lab.lab_id], lab.last_contact.timestamp())
            if lab.working_pcs is not None:
                working.add_metric([lab.lab_id], lab.working_pcs)
            if lab.pending_pcs is not None:
                pending.add_metric([lab.lab_id], lab.pending_pcs)
        yield from (enrolled, contact, working, pending)
        overdue = GaugeMetricFamily(
            "momtahan_exam_overdue_waves",
            "Waves of a published exam whose window ended without their results.",
            labels=["exam"],
        )
        for exam_id, waves in s.overdue_waves.items():
            overdue.add_metric([exam_id], waves)
        yield overdue
        planned, received = s.waves_now
        running = GaugeMetricFamily(
            "momtahan_running_exam_waves",
            "Waves of the exams whose window is open now, by whether results arrived.",
            labels=["results"],
        )
        running.add_metric(["received"], received)
        running.add_metric(["waiting"], planned - received)
        yield running
        failures = GaugeMetricFamily(
            "momtahan_login_failures_recent",
            "Failed sign-ins on the doctors' pages in the lockout window.",
        )
        failures.add_metric([], s.login_failures)
        yield failures
        b = s.backups
        if b is None:
            return
        if b.newest_archive is not None:
            newest = GaugeMetricFamily(
                "momtahan_backup_last_archive_timestamp_seconds", "Newest backup archive."
            )
            newest.add_metric([], b.newest_archive.timestamp())
            yield newest
        if b.restore_test_at is not None:
            tested = GaugeMetricFamily(
                "momtahan_backup_restore_test_timestamp_seconds", "Last restore test."
            )
            tested.add_metric([], b.restore_test_at.timestamp())
            yield tested
            ok = GaugeMetricFamily(
                "momtahan_backup_restore_test_ok", "1 if the last restore test passed."
            )
            ok.add_metric([], 1 if b.restore_test_ok else 0)
            yield ok


OPS = OpsCollector()
REGISTRY.register(OPS)


def metrics_app(token: str) -> Starlette:
    """GET /metrics with `Authorization: Bearer <token>`; everything else is 404."""
    expected = f"Bearer {token}".encode()

    async def metrics(request: Request) -> Response:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, expected):
            return PlainTextResponse("unauthorized", status_code=401)
        return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    return Starlette(routes=[Route("/metrics", metrics, methods=["GET"])])
