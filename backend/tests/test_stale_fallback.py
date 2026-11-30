"""LFW-3: after the provider reports its rate limit, the app stops calling it
for a cooldown and answers from expired data where it has some.

One fake monotonic clock drives both the cache's expiry and the service's
cooldown, so a test can move past either without sleeping.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.cache import TTLCache
from app.errors import RATE_LIMIT_DETAIL
from app.main import app
from app.models.flight import Airport, Flight, FlightPage, FlightSnapshot, FlightType
from app.providers.base import FlightProvider, ProviderError, RateLimitError
from app.routers.flights import build_flight_service, get_flight_service
from app.services.flight_service import FlightService

TTL = 300
COOLDOWN = 900
FETCHED = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


class _Clock:
    def __init__(self) -> None:
        self.now = 10_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _Provider(FlightProvider):
    """Answers with one flight, or raises `error` while it is set."""

    def __init__(self) -> None:
        self.error: ProviderError | None = None
        self.calls: list[str] = []

    async def get_flights(self, airport: str, flight_type: FlightType) -> FlightPage:
        self.calls.append(airport)
        if self.error is not None:
            raise self.error
        return FlightPage(flights=[_flight(airport)])

    async def get_flight_by_number(self, flight_number: str) -> list[Flight]:
        self.calls.append(flight_number)
        if self.error is not None:
            raise self.error
        return [_flight("JFK")]


def _flight(origin: str) -> Flight:
    return Flight(flight_number="AA1", origin=Airport(iata=origin), destination=Airport(iata="LAX"))


def _service() -> tuple[FlightService, _Provider, _Clock]:
    clock = _Clock()
    provider = _Provider()
    elapsed = {"start": clock.now}
    service = FlightService(
        provider=provider,
        cache=TTLCache[FlightSnapshot](ttl_seconds=TTL, clock=clock),
        # Wall-clock fetch times follow the same fake clock.
        clock=lambda: FETCHED + timedelta(seconds=clock.now - elapsed["start"]),
        cooldown_seconds=COOLDOWN,
        monotonic=clock,
    )
    return service, provider, clock


def _flights(service: FlightService, airport: str = "JFK", **kwargs):
    return asyncio.run(service.get_flights(airport, "departures", **kwargs))


def _rate_limited() -> RateLimitError:
    return RateLimitError("AviationStack rate limit or monthly quota exceeded")


# --- cooldown -----------------------------------------------------------------


def test_no_upstream_calls_during_the_cooldown() -> None:
    service, provider, clock = _service()
    provider.error = _rate_limited()

    with pytest.raises(RateLimitError):
        _flights(service, "JFK")
    for airport in ("JFK", "ATL", "LHR"):
        clock.advance(60)
        with pytest.raises(RateLimitError):
            _flights(service, airport)

    assert provider.calls == ["JFK"]


def test_calls_resume_once_the_cooldown_is_over() -> None:
    service, provider, clock = _service()
    provider.error = _rate_limited()
    with pytest.raises(RateLimitError):
        _flights(service)

    provider.error = None
    clock.advance(COOLDOWN)
    response = _flights(service)

    assert provider.calls == ["JFK", "JFK"]
    assert response.stale is False
    assert response.cached is False


def test_a_rate_limit_during_a_later_call_starts_a_new_cooldown() -> None:
    service, provider, clock = _service()
    provider.error = _rate_limited()
    with pytest.raises(RateLimitError):
        _flights(service)
    clock.advance(COOLDOWN)

    with pytest.raises(RateLimitError):
        _flights(service)
    clock.advance(COOLDOWN - 1)
    with pytest.raises(RateLimitError):
        _flights(service)

    assert provider.calls == ["JFK", "JFK"]


def test_other_provider_failures_start_no_cooldown() -> None:
    service, provider, _ = _service()
    provider.error = ProviderError("upstream 500")
    with pytest.raises(ProviderError):
        _flights(service)

    provider.error = None
    _flights(service)

    assert provider.calls == ["JFK", "JFK"]


def test_refused_requests_cost_the_client_no_upstream_allowance() -> None:
    service, provider, _ = _service()
    provider.error = _rate_limited()
    with pytest.raises(RateLimitError):
        _flights(service)
    guard_calls: list[None] = []

    with pytest.raises(RateLimitError):
        _flights(service, "ATL", before_upstream_call=lambda: guard_calls.append(None))

    assert guard_calls == []


# --- what the caller gets -----------------------------------------------------


def test_expired_data_is_served_stale_with_its_real_fetch_time() -> None:
    service, provider, clock = _service()
    fresh = _flights(service)
    clock.advance(TTL + 1)
    provider.error = _rate_limited()

    stale = _flights(service)

    assert provider.calls == ["JFK", "JFK"]
    assert stale.stale is True
    assert stale.cached is True
    assert stale.fetched_at == fresh.fetched_at == FETCHED
    assert stale.flights == fresh.flights


def test_expired_data_is_served_stale_throughout_the_cooldown() -> None:
    service, provider, clock = _service()
    _flights(service)
    clock.advance(TTL + 1)
    provider.error = _rate_limited()
    _flights(service)

    clock.advance(COOLDOWN / 2)
    response = _flights(service)

    assert response.stale is True
    assert response.fetched_at == FETCHED
    assert provider.calls == ["JFK", "JFK"]


def test_fresh_cache_hits_are_not_stale_during_the_cooldown() -> None:
    service, provider, clock = _service()
    provider.error = _rate_limited()
    with pytest.raises(RateLimitError):
        _flights(service, "ATL")
    clock.advance(COOLDOWN)
    provider.error = None
    _flights(service, "JFK")
    provider.error = _rate_limited()
    with pytest.raises(RateLimitError):
        _flights(service, "ATL")

    response = _flights(service, "JFK")

    assert response.cached is True
    assert response.stale is False


def test_with_nothing_cached_the_error_says_how_long_to_wait() -> None:
    service, provider, clock = _service()
    provider.error = _rate_limited()

    with pytest.raises(RateLimitError) as first:
        _flights(service)
    clock.advance(100)
    with pytest.raises(RateLimitError) as later:
        _flights(service, "ATL")

    assert first.value.retry_after_seconds == COOLDOWN
    assert later.value.retry_after_seconds == pytest.approx(COOLDOWN - 100)


def test_lookups_fall_back_to_stale_data_too() -> None:
    service, provider, clock = _service()
    asyncio.run(service.get_flight_by_number("AA1"))
    clock.advance(TTL + 1)
    provider.error = _rate_limited()

    response = asyncio.run(service.get_flight_by_number("AA1"))

    assert response.stale is True
    assert response.fetched_at == FETCHED


def test_every_caller_sharing_a_rate_limited_fetch_gets_the_stale_data() -> None:
    service, provider, clock = _service()
    _flights(service)
    clock.advance(TTL + 1)
    provider.error = _rate_limited()

    async def together():
        return await asyncio.gather(*(service.get_flights("JFK", "departures") for _ in range(5)))

    responses = asyncio.run(together())

    assert provider.calls == ["JFK", "JFK"]
    assert all(response.stale for response in responses)


# --- through the API ----------------------------------------------------------


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch):
    service, provider, clock = _service()
    monkeypatch.setitem(app.dependency_overrides, get_flight_service, lambda: service)
    with TestClient(app) as client:
        yield client, provider, clock


def test_api_answers_429_with_retry_after_when_nothing_is_cached(api) -> None:
    client, provider, clock = api
    provider.error = _rate_limited()

    first = client.get("/api/flights", params={"airport": "JFK"})
    clock.advance(300)
    second = client.get("/api/flights", params={"airport": "ATL"})

    assert (first.status_code, second.status_code) == (429, 429)
    assert first.headers["Retry-After"] == str(COOLDOWN)
    assert second.headers["Retry-After"] == str(COOLDOWN - 300)
    # The same body as any provider 429: no client-rate-limit code.
    assert second.json() == {"detail": RATE_LIMIT_DETAIL}
    assert provider.calls == ["JFK"]


def test_api_marks_stale_data_and_keeps_its_fetch_time(api) -> None:
    client, provider, clock = api
    client.get("/api/flights", params={"airport": "JFK"})
    clock.advance(TTL + 1)
    provider.error = _rate_limited()

    body = client.get("/api/flights", params={"airport": "JFK"}).json()

    assert body["stale"] is True
    assert body["cached"] is True
    assert datetime.fromisoformat(body["fetched_at"]) == FETCHED


def test_fresh_api_responses_are_not_stale(api) -> None:
    client, _, _ = api

    body = client.get("/api/flights", params={"airport": "JFK"}).json()

    assert body["stale"] is False


def test_the_cooldown_comes_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROVIDER_COOLDOWN_SECONDS", "120")
    settings = Settings(aviationstack_api_key="test-key")

    async def build() -> FlightService:
        import httpx

        async with httpx.AsyncClient() as client:
            return build_flight_service(settings, client)

    service = asyncio.run(build())

    assert settings.provider_cooldown_seconds == 120
    assert service._cooldown_seconds == 120
