"""Logging, request logs and counters (LFW-6).

- `configure_logging` gives the `app` loggers a handler that writes one JSON
  object per line to stdout. Uvicorn configures only its own loggers, so
  without it the app's INFO records were dropped.
- `AccessLogMiddleware` logs every request (method, path, status, duration
  and, for flight routes, whether the cache answered it) and counts them.
- `instrument_http_client` logs every upstream call's status and latency and
  counts the calls.
- `Metrics` holds the counters, which `GET /metrics` reports.

Nothing here logs a query string: AviationStack's key travels in one. Paths
are all that is written, for requests and upstream calls alike.
"""

import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from starlette.types import ASGIApp, Message, Receive, Scope, Send

APP_LOGGER = "app"
access_logger = logging.getLogger("app.access")
upstream_logger = logging.getLogger("app.upstream")

# Requests that are logged at DEBUG instead of INFO: the host's health check
# polls this every few seconds and would drown everything else.
QUIET_PATHS = frozenset({"/healthz"})


# --- metrics ------------------------------------------------------------------


@dataclass
class _Timing:
    count: int = 0
    total: float = 0.0
    max: float = 0.0


class Metrics:
    """In-process counters and timings. Like the cache, per process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started = clock()
        self._counters: Counter[str] = Counter()
        self._timings: dict[str, _Timing] = {}

    def increment(self, name: str, by: int = 1) -> None:
        self._counters[name] += by

    def observe(self, name: str, value: float) -> None:
        timing = self._timings.setdefault(name, _Timing())
        timing.count += 1
        timing.total += value
        timing.max = max(timing.max, value)

    def count(self, name: str) -> int:
        return self._counters[name]

    def snapshot(self) -> dict[str, Any]:
        return {
            "uptime_seconds": round(self._clock() - self._started, 3),
            "counters": dict(sorted(self._counters.items())),
            "timings": {
                name: {
                    "count": timing.count,
                    "mean": round(timing.total / timing.count, 3),
                    "max": round(timing.max, 3),
                }
                for name, timing in sorted(self._timings.items())
            },
        }


# --- what a request did -------------------------------------------------------

# Fields code deeper in the request (the flight service) adds to that
# request's log line. The middleware puts a fresh dict here for each request;
# anything that runs with a copy of its context (a dependency in a worker
# thread) still holds the same dict.
_request_fields: ContextVar[dict[str, Any] | None] = ContextVar("request_fields", default=None)


def note_request(**fields: Any) -> None:
    """Adds `fields` to the current request's log line. Outside a request
    (a test calling a service directly) it does nothing."""
    current = _request_fields.get()
    if current is not None:
        current.update(fields)


# --- logging ------------------------------------------------------------------


class JsonFormatter(logging.Formatter):
    """One JSON object per record: time, level, logger, message, and the
    record's `fields` (passed as `extra={"fields": {...}}`) merged in."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


class _AppLogHandler(logging.StreamHandler):
    """Marks the handler this module installed, so it is installed once."""


def configure_logging(level: str = "INFO") -> None:
    """Sends the `app` loggers' records to stdout as JSON at `level`.

    Safe to call more than once (each app the tests build calls it): the
    handler is added only the first time. Records still propagate, so a
    handler a host or test puts on the root logger sees them as well.
    """
    logger = logging.getLogger(APP_LOGGER)
    logger.setLevel(level.upper())
    if not any(isinstance(handler, _AppLogHandler) for handler in logger.handlers):
        handler = _AppLogHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)


# --- requests -----------------------------------------------------------------


class AccessLogMiddleware:
    """Logs and counts every HTTP request.

    A plain ASGI middleware rather than Starlette's BaseHTTPMiddleware, so
    the route runs in the same context as the middleware and `note_request`
    reaches the right log line.
    """

    def __init__(self, app: ASGIApp, metrics: Metrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        # Unless the app gets as far as starting a response, the server
        # answers 500 for it.
        status = 500
        fields: dict[str, Any] = {}
        token = _request_fields.set(fields)

        async def send_and_record_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_record_status)
        finally:
            _request_fields.reset(token)
            duration_ms = (time.perf_counter() - started) * 1000
            self.metrics.increment("http.requests")
            if status == 429:
                self.metrics.increment("http.responses_429")
            elif status >= 500:
                self.metrics.increment("http.responses_5xx")
            path = scope["path"]
            access_logger.log(
                logging.DEBUG if path in QUIET_PATHS else logging.INFO,
                "%s %s %d",
                scope["method"],
                path,
                status,
                extra={
                    "fields": {
                        "event": "request",
                        "method": scope["method"],
                        "path": path,
                        "status": status,
                        "duration_ms": round(duration_ms, 2),
                        "cache": fields.get("cache"),
                    }
                },
            )


# --- upstream calls -----------------------------------------------------------

_STARTED = "lfw_started_at"


def instrument_http_client(client: httpx.AsyncClient, metrics: Metrics) -> None:
    """Adds hooks to `client` that count each upstream call and log its
    status and latency (to the response headers).

    A call that fails before any response (a timeout, a refused connection)
    is counted but logs no status; the provider turns it into a
    ProviderError, which app.errors logs.
    """

    async def on_request(request: httpx.Request) -> None:
        request.extensions[_STARTED] = time.perf_counter()
        metrics.increment("upstream.calls")

    async def on_response(response: httpx.Response) -> None:
        request = response.request
        started = request.extensions.get(_STARTED)
        latency_ms = (time.perf_counter() - started) * 1000 if started is not None else None
        if latency_ms is not None:
            metrics.observe("upstream.latency_ms", latency_ms)
        if response.status_code == 429:
            metrics.increment("upstream.responses_429")
        upstream_logger.info(
            "%s %s%s %d",
            request.method,
            request.url.host,
            request.url.path,
            response.status_code,
            extra={
                "fields": {
                    "event": "upstream_call",
                    "method": request.method,
                    "host": request.url.host,
                    "path": request.url.path,
                    "status": response.status_code,
                    "latency_ms": round(latency_ms, 2) if latency_ms is not None else None,
                }
            },
        )

    hooks = client.event_hooks
    client.event_hooks = {
        "request": [*hooks.get("request", []), on_request],
        "response": [*hooks.get("response", []), on_response],
    }
