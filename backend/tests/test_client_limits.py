"""LFW-5: unknown airports are refused without a provider call, and each
client is held to a request allowance and a smaller provider-call allowance."""

from collections.abc import Callable, Iterator

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.cache import TTLCache
from app.core.rate_limit import UNKNOWN_CLIENT, FixedWindowRateLimiter, client_key
from app.errors import CLIENT_RATE_LIMITED_CODE, UNKNOWN_AIRPORT_CODE
from app.main import create_app
from app.models.flight import Flight, FlightSnapshot, FlightType
from app.providers.base import FlightProvider
from app.routers.flights import get_flight_service
from app.services.flight_service import FlightService


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# --- FixedWindowRateLimiter --------------------------------------------------


def test_limiter_allows_the_limit_then_refuses_with_time_left() -> None:
    clock = _Clock()
    limiter = FixedWindowRateLimiter(
        limit=3, window_seconds=60, max_clients=10, clock=clock
    )

    assert [limiter.hit("a") for _ in range(3)] == [None, None, None]
    clock.advance(20)
    assert limiter.hit("a") == pytest.approx(40)


def test_limiter_opens_a_new_window_once_the_old_one_closes() -> None:
    clock = _Clock()
    limiter = FixedWindowRateLimiter(
        limit=1, window_seconds=60, max_clients=10, clock=clock
    )

    assert limiter.hit("a") is None
    assert limiter.hit("a") is not None
    clock.advance(60)
    assert limiter.hit("a") is None


def test_refused_hits_do_not_extend_the_wait() -> None:
    clock = _Clock()
    limiter = FixedWindowRateLimiter(
        limit=1, window_seconds=60, max_clients=10, clock=clock
    )
    limiter.hit("a")

    for _ in range(5):
        clock.advance(10)
        limiter.hit("a")

    clock.advance(10)
    assert limiter.hit("a") is None


def test_limiter_counts_each_key_separately() -> None:
    limiter = FixedWindowRateLimiter(
        limit=1, window_seconds=60, max_clients=10, clock=_Clock()
    )

    assert limiter.hit("a") is None
    assert limiter.hit("b") is None
    assert limiter.hit("a") is not None


def test_limiter_never_tracks_more_than_max_clients() -> None:
    clock = _Clock()
    limiter = FixedWindowRateLimiter(
        limit=1, window_seconds=60, max_clients=3, clock=clock
    )

    for key in "abcdef":
        limiter.hit(key)
        clock.advance(1)

    assert len(limiter) == 3
    # The oldest windows were dropped to make room, so "a" starts afresh.
    assert limiter.hit("a") is None


def test_closed_windows_are_dropped_when_a_new_key_arrives() -> None:
    clock = _Clock()
    limiter = FixedWindowRateLimiter(
        limit=1, window_seconds=60, max_clients=10, clock=clock
    )
    limiter.hit("a")
    limiter.hit("b")
    clock.advance(61)

    limiter.hit("c")

    assert len(limiter) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0, "window_seconds": 60, "max_clients": 1},
        {"limit": 1, "window_seconds": 0, "max_clients": 1},
        {"limit": 1, "window_seconds": 60, "max_clients": 0},
    ],
)
def test_limiter_rejects_nonsense_settings(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        FixedWindowRateLimiter(**kwargs)


# --- client_key --------------------------------------------------------------


def test_forwarded_for_is_ignored_without_trusted_proxies() -> None:
    assert client_key("10.0.0.1", ["203.0.113.9"], trusted_proxy_hops=0) == "10.0.0.1"


def test_client_is_the_entry_the_outermost_trusted_proxy_added() -> None:
    # The client forged the first entry; our one proxy appended the real one.
    assert (
        client_key("10.0.0.1", ["1.2.3.4, 203.0.113.9"], trusted_proxy_hops=1)
        == "203.0.113.9"
    )
    assert (
        client_key(
            "10.0.0.1", ["1.2.3.4", "203.0.113.9, 10.0.0.2"], trusted_proxy_hops=2
        )
        == "203.0.113.9"
    )


@pytest.mark.parametrize("forwarded_for", [[], ["not-an-ip"]])
def test_peer_address_is_used_when_the_header_cannot_be_trusted(
    forwarded_for: list[str],
) -> None:
    assert client_key("10.0.0.1", forwarded_for, trusted_proxy_hops=1) == "10.0.0.1"


def test_ipv6_clients_are_counted_by_their_slash_64() -> None:
    first = client_key("2001:db8:1:2::1", [], trusted_proxy_hops=0)
    second = client_key("2001:db8:1:2:ffff::9", [], trusted_proxy_hops=0)

    assert first == second == "2001:db8:1:2::/64"
    assert client_key("::ffff:192.0.2.7", [], trusted_proxy_hops=0) == "192.0.2.7"


@pytest.mark.parametrize("peer", [None, "testclient"])
def test_requests_without_a_usable_peer_share_one_key(peer: str | None) -> None:
    assert client_key(peer, [], trusted_proxy_hops=0) == UNKNOWN_CLIENT


# --- through the app ---------------------------------------------------------


class _CountingProvider(FlightProvider):
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_flights(self, airport: str, flight_type: FlightType) -> list[Flight]:
        self.calls.append(airport)
        return []

    async def get_flight_by_number(self, flight_number: str) -> list[Flight]:
        self.calls.append(flight_number)
        return []


def _refuse_upstream(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected upstream call to {request.url}")


def _app(clock: _Clock, **limits: int) -> tuple[FastAPI, _CountingProvider]:
    settings = Settings(
        aviationstack_api_key="test-key",
        rate_limit_requests=limits.get("requests", 100),
        rate_limit_window_seconds=60,
        rate_limit_upstream_calls=limits.get("upstream_calls", 100),
        rate_limit_upstream_window_seconds=3600,
        trusted_proxy_hops=limits.get("trusted_proxy_hops", 0),
    )
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(_refuse_upstream)
        ),
        rate_limit_clock=clock,
    )
    provider = _CountingProvider()
    service = FlightService(
        provider=provider, cache=TTLCache[FlightSnapshot](ttl_seconds=300)
    )
    app.dependency_overrides[get_flight_service] = lambda: service
    return app, provider


MakeClient = Callable[..., tuple[TestClient, _CountingProvider]]


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def client_for(clock: _Clock) -> Iterator[MakeClient]:
    """Builds an app with the given limits and starts it; stops it afterwards."""
    clients: list[TestClient] = []

    def make(**limits: int) -> tuple[TestClient, _CountingProvider]:
        app, provider = _app(clock, **limits)
        test_client = TestClient(app)
        test_client.__enter__()
        clients.append(test_client)
        return test_client, provider

    yield make
    for test_client in clients:
        test_client.__exit__(None, None, None)


@pytest.mark.parametrize("code", ["QQQ", "zzz"])
def test_unknown_airport_is_404_without_an_upstream_call(
    client_for: MakeClient, code: str
) -> None:
    client, provider = client_for()

    response = client.get("/api/flights", params={"airport": code})

    assert response.status_code == 404
    assert response.json()["code"] == UNKNOWN_AIRPORT_CODE
    assert code.upper() in response.json()["detail"]
    assert provider.calls == []


def test_known_airport_in_any_case_reaches_the_provider(client_for: MakeClient) -> None:
    client, provider = client_for()

    response = client.get("/api/flights", params={"airport": "jfk"})

    assert response.status_code == 200
    assert provider.calls == ["JFK"]


def test_too_many_requests_is_429_with_retry_after(
    client_for: MakeClient, clock: _Clock
) -> None:
    client, _ = client_for(requests=3)

    statuses = [
        client.get("/api/flights", params={"airport": "JFK"}).status_code
        for _ in range(3)
    ]
    clock.advance(15)
    refused = client.get("/api/flights", params={"airport": "JFK"})

    assert statuses == [200, 200, 200]
    assert refused.status_code == 429
    assert refused.json()["code"] == CLIENT_RATE_LIMITED_CODE
    assert refused.headers["Retry-After"] == "45"

    clock.advance(45)
    assert client.get("/api/flights", params={"airport": "JFK"}).status_code == 200


def test_requests_that_fail_validation_still_count(client_for: MakeClient) -> None:
    client, provider = client_for(requests=2)

    client.get("/api/flights", params={"airport": "QQQ"})
    client.get("/api/flights", params={"airport": "1"})

    assert client.get("/api/flights", params={"airport": "JFK"}).status_code == 429
    assert provider.calls == []


def test_upstream_allowance_stops_provider_calls_but_not_cache_hits(
    client_for: MakeClient,
) -> None:
    client, provider = client_for(upstream_calls=2)

    assert client.get("/api/flights", params={"airport": "JFK"}).status_code == 200
    lookup = client.get("/api/flights/lookup", params={"flight_number": "AA100"})
    refused = client.get("/api/flights", params={"airport": "LHR"})
    cached = client.get("/api/flights", params={"airport": "JFK"})

    assert lookup.status_code == 200
    assert refused.status_code == 429
    assert refused.json()["code"] == CLIENT_RATE_LIMITED_CODE
    assert int(refused.headers["Retry-After"]) == 3600
    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert provider.calls == ["JFK", "AA100"]


def test_each_client_behind_the_proxy_has_its_own_allowance(
    client_for: MakeClient,
) -> None:
    client, _ = client_for(requests=1, trusted_proxy_hops=1)

    def get(ip: str) -> int:
        return client.get(
            "/api/flights", params={"airport": "JFK"}, headers={"X-Forwarded-For": ip}
        ).status_code

    assert get("203.0.113.1") == 200
    assert get("203.0.113.2") == 200
    assert get("203.0.113.1") == 429


@pytest.mark.parametrize(
    ("path", "params"),
    [
        # Each request is refused by validation or answered locally, so none
        # of them reaches weather or position upstreams.
        ("/api/weather", {"airport": "1"}),
        ("/api/position", {"callsign": "!"}),
        ("/api/airports", {"codes": "JFK"}),
    ],
)
def test_weather_and_position_routes_are_limited_too(
    client_for: MakeClient, path: str, params: dict[str, str]
) -> None:
    client, _ = client_for(requests=1)

    first = client.get(path, params=params)
    second = client.get(path, params=params)

    assert first.status_code != 429
    assert second.status_code == 429
    assert second.json()["code"] == CLIENT_RATE_LIMITED_CODE


def test_limits_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "7")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "30")
    monkeypatch.setenv("RATE_LIMIT_UPSTREAM_CALLS", "2")
    monkeypatch.setenv("RATE_LIMIT_UPSTREAM_WINDOW_SECONDS", "600")
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")

    settings = Settings(aviationstack_api_key="test-key")

    assert (
        settings.rate_limit_requests,
        settings.rate_limit_window_seconds,
        settings.rate_limit_upstream_calls,
        settings.rate_limit_upstream_window_seconds,
        settings.trusted_proxy_hops,
    ) == (7, 30, 2, 600, 1)
