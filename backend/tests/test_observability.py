"""LFW-6: health check, structured request and upstream-call logs, counters.

The app runs end to end here, with AviationStack replaced by a mocked
transport, so the logs and counters come from real requests.
"""

import json
import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.observability import APP_LOGGER, JsonFormatter, Metrics, configure_logging
from app.main import create_app

API_KEY = "observability-test-key-123"
REPO_ROOT = Path(__file__).resolve().parents[2]


class _Upstream:
    """Stands in for AviationStack: answers `status` and counts calls."""

    def __init__(self) -> None:
        self.status = 200
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.status == 429:
            return httpx.Response(429, json={"error": {"code": "rate_limit_reached"}})
        return httpx.Response(200, json={"data": [], "pagination": {"total": 0}})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def upstream() -> _Upstream:
    return _Upstream()


@pytest.fixture
def client(upstream: _Upstream):
    app = create_app(
        Settings(aviationstack_api_key=API_KEY, rate_limit_requests=2),
        http_client_factory=upstream.client,
    )
    with TestClient(app) as test_client:
        yield test_client


def _records(caplog: pytest.LogCaptureFixture, event: str) -> list[dict]:
    return [
        record.fields  # type: ignore[attr-defined]
        for record in caplog.records
        if getattr(record, "fields", {}).get("event") == event
    ]


# --- /healthz -----------------------------------------------------------------


def test_healthz_is_200_without_an_upstream_call(client: TestClient, upstream: _Upstream) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert upstream.calls == 0


def test_healthz_is_never_rate_limited(client: TestClient) -> None:
    # The fixture allows two /api requests per window; the health check is
    # outside /api, so polling it does not count.
    statuses = {client.get("/healthz").status_code for _ in range(10)}

    assert statuses == {200}
    assert client.get("/api/flights", params={"airport": "JFK"}).status_code == 200


def test_render_uses_healthz_as_its_health_check() -> None:
    render = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")

    assert "healthCheckPath: /healthz" in render


# --- request logs -------------------------------------------------------------


def test_each_request_logs_method_path_status_duration_and_cache(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=APP_LOGGER)

    client.get("/api/flights", params={"airport": "JFK"})
    client.get("/api/flights", params={"airport": "JFK"})

    first, second = _records(caplog, "request")
    for line in (first, second):
        assert line["method"] == "GET"
        assert line["path"] == "/api/flights"
        assert line["status"] == 200
        assert isinstance(line["duration_ms"], float) and line["duration_ms"] >= 0
    assert (first["cache"], second["cache"]) == ("miss", "hit")


def test_requests_that_never_reach_the_cache_log_no_cache_outcome(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=APP_LOGGER)

    client.get("/api/flights", params={"airport": "QQQ"})

    (line,) = _records(caplog, "request")
    assert line["status"] == 404
    assert line["cache"] is None


def test_health_checks_are_logged_quietly(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=APP_LOGGER)

    client.get("/healthz")

    (record,) = [r for r in caplog.records if getattr(r, "fields", {}).get("path") == "/healthz"]
    assert record.levelno == logging.DEBUG


def test_log_lines_are_json() -> None:
    record = logging.LogRecord("app.access", logging.INFO, __file__, 1, "GET / 200", None, None)
    record.fields = {"event": "request", "status": 200}

    line = json.loads(JsonFormatter().format(record))

    assert line["level"] == "INFO"
    assert line["logger"] == "app.access"
    assert line["message"] == "GET / 200"
    assert line["event"] == "request"
    assert line["status"] == 200
    assert line["time"].endswith("+00:00")


def test_configure_logging_installs_its_handler_once() -> None:
    logger = logging.getLogger(APP_LOGGER)
    configure_logging("INFO")
    configure_logging("DEBUG")

    ours = [h for h in logger.handlers if isinstance(h.formatter, JsonFormatter)]

    assert len(ours) == 1
    assert logger.level == logging.DEBUG
    configure_logging("INFO")


def test_log_level_setting_ignores_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "warning")

    assert Settings(aviationstack_api_key=API_KEY).log_level == "WARNING"


# --- upstream-call logs -------------------------------------------------------


def test_each_upstream_call_logs_its_status_and_latency(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=APP_LOGGER)

    client.get("/api/flights", params={"airport": "JFK"})
    client.get("/api/flights", params={"airport": "JFK"})

    (call,) = _records(caplog, "upstream_call")
    assert call["status"] == 200
    assert call["host"] == "api.aviationstack.com"
    assert isinstance(call["latency_ms"], float) and call["latency_ms"] >= 0


def test_upstream_logs_never_contain_the_query_string(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=APP_LOGGER)

    client.get("/api/flights", params={"airport": "JFK"})

    formatter = JsonFormatter()
    written = "\n".join(
        formatter.format(record) for record in caplog.records if record.name.startswith("app.")
    )
    assert "upstream_call" in written
    assert API_KEY not in written
    assert "access_key" not in written


# --- counters -----------------------------------------------------------------


def test_counters_record_hits_misses_and_upstream_calls(client: TestClient) -> None:
    client.get("/api/flights", params={"airport": "JFK"})
    client.get("/api/flights", params={"airport": "JFK"})

    counters = client.get("/metrics").json()["counters"]

    assert counters["flights.cache_misses"] == 1
    assert counters["flights.cache_hits"] == 1
    assert counters["upstream.calls"] == 1
    # The two flight requests; /metrics itself is counted once it has answered.
    assert counters["http.requests"] == 2


def test_counters_record_429s(client: TestClient, upstream: _Upstream) -> None:
    upstream.status = 429

    assert client.get("/api/flights", params={"airport": "JFK"}).status_code == 429
    # The cooldown answers the next one without calling upstream.
    assert client.get("/api/flights", params={"airport": "ATL"}).status_code == 429
    # This one is over the per-client limit of two.
    assert client.get("/api/flights", params={"airport": "LHR"}).status_code == 429

    counters = client.get("/metrics").json()["counters"]

    assert counters["http.responses_429"] == 3
    assert counters["upstream.responses_429"] == 1
    assert counters["provider.rate_limited"] == 1
    assert counters["upstream.calls"] == 1


def test_metrics_report_upstream_latency(client: TestClient) -> None:
    client.get("/api/flights", params={"airport": "JFK"})

    timing = client.get("/metrics").json()["timings"]["upstream.latency_ms"]

    assert timing["count"] == 1
    assert timing["max"] >= timing["mean"] >= 0


def test_metrics_snapshot_without_traffic() -> None:
    ticks = iter([100.0, 102.5])
    snapshot = Metrics(clock=lambda: next(ticks)).snapshot()

    assert snapshot == {"uptime_seconds": 2.5, "counters": {}, "timings": {}}
