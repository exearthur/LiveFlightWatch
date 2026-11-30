"""LFW-9: a board the provider cut off at its page size is reported as
partial, from the adapter through the cache to the API response.

The numbers come from the one real AviationStack call spent on this
(ATL departures, 2026-11-13, no `limit` sent): the response held 100 rows
and `pagination` was {limit: 100, offset: 0, count: 100, total: 4881}.
"""

import asyncio
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.cache import TTLCache
from app.main import app
from app.models.flight import Airport, Flight, FlightPage, FlightSnapshot, FlightType
from app.providers.aviationstack import AviationStackProvider
from app.providers.base import FlightProvider
from app.routers.flights import get_flight_service
from app.services.flight_service import FlightService

ATL_PAGINATION = {"limit": 100, "offset": 0, "count": 100, "total": 4881}


def _raw_row(number: int) -> dict[str, Any]:
    return {
        "flight_status": "scheduled",
        "departure": {
            "iata": "ATL",
            "timezone": "America/New_York",
            "scheduled": "2026-11-13T09:00:00+00:00",
        },
        "arrival": {"iata": "JFK", "timezone": "America/New_York"},
        "airline": {"name": "Delta Air Lines"},
        "flight": {"iata": f"DL{number}", "icao": f"DAL{number}"},
    }


def _get_flights(body: dict[str, Any]) -> tuple[FlightPage, dict[str, Any]]:
    """Runs the adapter against `body`; also returns the params it sent."""
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = body
    response.text = ""
    client = MagicMock(spec=httpx.AsyncClient)
    client.get = AsyncMock(return_value=response)
    provider = AviationStackProvider(
        api_key="test-key", base_url="https://example.invalid", client=client
    )
    page = asyncio.run(provider.get_flights("ATL", "departures"))
    return page, client.get.call_args.kwargs["params"]


# --- the adapter -------------------------------------------------------------


def test_first_page_of_a_busy_airport_is_marked_truncated() -> None:
    rows = [_raw_row(n) for n in range(100)]

    page, _ = _get_flights({"pagination": ATL_PAGINATION, "data": rows})

    assert len(page.flights) == 100
    assert page.truncated is True
    assert page.total_available == 4881


def test_only_one_page_is_requested() -> None:
    _, params = _get_flights({"pagination": ATL_PAGINATION, "data": [_raw_row(1)]})

    # One call per search: no paging through the rest of the 4,881 rows.
    assert "offset" not in params
    assert "limit" not in params


def test_the_page_end_counts_the_rows_actually_received() -> None:
    # `count` claims 100, but only two rows came back: still partial.
    pagination = {**ATL_PAGINATION, "total": 101}

    page, _ = _get_flights({"pagination": pagination, "data": [_raw_row(1), _raw_row(2)]})

    assert page.truncated is True
    assert page.total_available == 101


@pytest.mark.parametrize(
    "pagination",
    [
        {"limit": 100, "offset": 0, "count": 3, "total": 3},
        # A total below what arrived is the provider being wrong, not partial.
        {"limit": 100, "offset": 0, "count": 3, "total": 2},
    ],
)
def test_a_complete_board_is_not_truncated(pagination: dict[str, int]) -> None:
    page, _ = _get_flights({"pagination": pagination, "data": [_raw_row(n) for n in range(3)]})

    assert page.truncated is False
    assert page.total_available is None


@pytest.mark.parametrize(
    "body_extra",
    [
        {},
        {"pagination": None},
        {"pagination": "100 of 4881"},
        {"pagination": {"total": "4881"}},
        {"pagination": {"total": True}},
        {"pagination": {"total": 4881.0}},
    ],
    ids=["absent", "null", "string", "string-total", "bool-total", "float-total"],
)
def test_missing_or_malformed_pagination_is_read_as_complete(
    body_extra: dict[str, Any],
) -> None:
    page, _ = _get_flights({"data": [_raw_row(1)], **body_extra})

    assert len(page.flights) == 1
    assert page.truncated is False
    assert page.total_available is None


def test_a_malformed_offset_is_read_as_the_first_page() -> None:
    pagination = {"offset": "0", "total": 5}

    page, _ = _get_flights({"pagination": pagination, "data": [_raw_row(1)]})

    assert page.truncated is True
    assert page.total_available == 5


# --- through the service and the API -----------------------------------------


class _PagedProvider(FlightProvider):
    def __init__(self, page: FlightPage) -> None:
        self.page = page
        self.calls = 0

    async def get_flights(self, airport: str, flight_type: FlightType) -> FlightPage:
        self.calls += 1
        return self.page

    async def get_flight_by_number(self, flight_number: str) -> list[Flight]:
        self.calls += 1
        return list(self.page.flights)


def _flight() -> Flight:
    return Flight(
        flight_number="DL1",
        origin=Airport(iata="ATL"),
        destination=Airport(iata="JFK"),
        scheduled_time=datetime(2026, 11, 13, 14, 0, tzinfo=timezone.utc),
    )


def _service(page: FlightPage) -> tuple[FlightService, _PagedProvider]:
    provider = _PagedProvider(page)
    return FlightService(
        provider=provider, cache=TTLCache[FlightSnapshot](ttl_seconds=300)
    ), provider


def test_truncation_survives_the_cache() -> None:
    service, provider = _service(
        FlightPage(flights=[_flight()], truncated=True, total_available=4881)
    )

    async def twice():
        return (
            await service.get_flights("ATL", "departures"),
            await service.get_flights("ATL", "departures"),
        )

    first, second = asyncio.run(twice())

    assert provider.calls == 1
    assert (first.cached, second.cached) == (False, True)
    for response in (first, second):
        assert response.truncated is True
        assert response.total_available == 4881


def test_lookups_are_never_truncated() -> None:
    service, _ = _service(FlightPage(flights=[_flight()], truncated=True, total_available=9))

    response = asyncio.run(service.get_flight_by_number("DL1"))

    assert response.flights == [_flight()]
    assert not hasattr(response, "truncated")


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (
            FlightPage(flights=[_flight()], truncated=True, total_available=4881),
            {"truncated": True, "total_available": 4881},
        ),
        (FlightPage(flights=[_flight()]), {"truncated": False, "total_available": None}),
    ],
    ids=["partial", "complete"],
)
def test_api_response_says_whether_the_board_is_partial(
    monkeypatch: pytest.MonkeyPatch, page: FlightPage, expected: dict[str, Any]
) -> None:
    service, _ = _service(page)
    monkeypatch.setitem(app.dependency_overrides, get_flight_service, lambda: service)

    with TestClient(app) as client:
        body = client.get("/api/flights", params={"airport": "ATL"}).json()

    assert {key: body[key] for key in expected} == expected
    assert len(body["flights"]) == 1
