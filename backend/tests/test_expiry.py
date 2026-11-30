"""LFW-12: each flight response says when asking again can first return newer
data, so clients poll then instead of on a fixed interval."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.cache import TTLCache
from app.main import app
from app.models.flight import Airport, Flight, FlightPage, FlightSnapshot, FlightType
from app.providers.base import FlightProvider, RateLimitError
from app.routers.flights import get_flight_service
from app.services.flight_service import FlightService

TTL = 300
COOLDOWN = 900
START = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


class _Clock:
    """Monotonic seconds; the wall clock below follows it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def wall(self) -> datetime:
        return START + timedelta(seconds=self.now)


class _Provider(FlightProvider):
    def __init__(self) -> None:
        self.rate_limited = False

    async def get_flights(self, airport: str, flight_type: FlightType) -> FlightPage:
        if self.rate_limited:
            raise RateLimitError("quota spent")
        return FlightPage(flights=[_flight()])

    async def get_flight_by_number(self, flight_number: str) -> list[Flight]:
        if self.rate_limited:
            raise RateLimitError("quota spent")
        return [_flight()]


def _flight() -> Flight:
    return Flight(flight_number="AA1", origin=Airport(iata="JFK"), destination=Airport(iata="LAX"))


def _service() -> tuple[FlightService, _Provider, _Clock]:
    clock = _Clock()
    provider = _Provider()
    service = FlightService(
        provider=provider,
        cache=TTLCache[FlightSnapshot](ttl_seconds=TTL, clock=clock),
        clock=clock.wall,
        cooldown_seconds=COOLDOWN,
        monotonic=clock,
    )
    return service, provider, clock


def test_fresh_data_expires_one_ttl_after_it_was_fetched() -> None:
    service, _, _ = _service()

    response = asyncio.run(service.get_flights("JFK", "departures"))

    assert response.fetched_at == START
    assert response.expires_at == START + timedelta(seconds=TTL)


def test_a_cache_hit_reports_the_same_expiry_as_the_fetch() -> None:
    service, _, clock = _service()
    first = asyncio.run(service.get_flights("JFK", "departures"))

    clock.now += 200
    second = asyncio.run(service.get_flights("JFK", "departures"))

    assert second.cached is True
    assert second.expires_at == first.expires_at


def test_a_lookup_reports_its_expiry_too() -> None:
    service, _, _ = _service()

    response = asyncio.run(service.get_flight_by_number("AA1"))

    assert response.expires_at == START + timedelta(seconds=TTL)


def test_stale_data_expires_when_the_cooldown_ends() -> None:
    service, provider, clock = _service()
    asyncio.run(service.get_flights("JFK", "departures"))
    clock.now += TTL + 1
    provider.rate_limited = True
    first_stale = asyncio.run(service.get_flights("JFK", "departures"))

    clock.now += 100
    later_stale = asyncio.run(service.get_flights("JFK", "departures"))

    cooldown_ends = START + timedelta(seconds=TTL + 1 + COOLDOWN)
    assert first_stale.stale and later_stale.stale
    # Already past its own expiry, so the earliest newer data is after the cooldown.
    assert first_stale.expires_at == cooldown_ends
    assert later_stale.expires_at == cooldown_ends


def test_the_api_returns_expires_at(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, _ = _service()
    monkeypatch.setitem(app.dependency_overrides, get_flight_service, lambda: service)

    with TestClient(app) as client:
        board = client.get("/api/flights", params={"airport": "JFK"}).json()
        lookup = client.get("/api/flights/lookup", params={"flight_number": "AA1"}).json()

    for body in (board, lookup):
        assert datetime.fromisoformat(body["expires_at"]) == START + timedelta(seconds=TTL)
