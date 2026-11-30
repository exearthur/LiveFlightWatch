from collections.abc import Callable
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Query, Request

from app.config import Settings
from app.core.airport_codes import UnknownAirportCodeError, airport_for_iata
from app.core.cache import TTLCache
from app.core.observability import Metrics
from app.models.flight import (
    FlightLookupResponse,
    FlightSnapshot,
    FlightsResponse,
    FlightType,
)
from app.providers.factory import build_provider
from app.routers.dependencies import enforce_request_limit, get_upstream_call_guard
from app.services.flight_service import FlightService

router = APIRouter(
    prefix="/api",
    tags=["flights"],
    dependencies=[Depends(enforce_request_limit)],
)

# AviationStack's flight_iata format is typically a 2-3 letter airline code
# followed by a 1-4 digit flight number (e.g. "AA100", "DL2042"), with an
# occasional trailing letter suffix. Validated loosely on purpose.
FLIGHT_NUMBER_PATTERN = "^[A-Za-z]{2,3}[0-9]{1,4}[A-Za-z]?$"


def build_flight_service(
    settings: Settings, http_client: httpx.AsyncClient, metrics: Metrics | None = None
) -> FlightService:
    """Builds the service the routes use. Called once, by the app's lifespan,
    with the HTTP client the lifespan owns."""
    provider = build_provider(settings, http_client)
    cache: TTLCache[FlightSnapshot] = TTLCache(
        ttl_seconds=settings.cache_ttl_seconds,
        max_entries=settings.cache_max_entries,
    )
    return FlightService(
        provider=provider,
        cache=cache,
        cooldown_seconds=settings.provider_cooldown_seconds,
        metrics=metrics,
    )


def get_flight_service(request: Request) -> FlightService:
    """The service the app's lifespan built at startup.

    There is deliberately no fallback that builds one on demand: that would
    need an HTTP client of its own, outside the lifespan that closes it.
    """
    service = getattr(request.app.state, "flight_service", None)
    if not isinstance(service, FlightService):
        raise RuntimeError(
            "The flight service is not available: it is built by the application "
            "lifespan, which has not run (or has already shut down)."
        )
    return service


FlightServiceDep = Annotated[FlightService, Depends(get_flight_service)]
UpstreamCallGuardDep = Annotated[Callable[[], None], Depends(get_upstream_call_guard)]

# Provider failures are not caught here. ProviderError and RateLimitError
# propagate to the handler registered in app/errors.py, which is the single
# place they are mapped to a 502 or 429. The same goes for UnknownAirportCodeError
# (404) and ClientRateLimitedError (429).


@router.get("/flights", response_model=FlightsResponse)
async def get_flights(
    service: FlightServiceDep,
    before_upstream_call: UpstreamCallGuardDep,
    airport: Annotated[str, Query(pattern="^[A-Za-z]{3}$")],
    flight_type: Annotated[FlightType, Query(alias="type")] = "departures",
) -> FlightsResponse:
    code = airport.upper()
    # Checked here, before the service is involved, so a code that is not a
    # real airport can never cost a provider call.
    if airport_for_iata(code) is None:
        raise UnknownAirportCodeError(code)
    return await service.get_flights(code, flight_type, before_upstream_call=before_upstream_call)


@router.get("/flights/lookup", response_model=FlightLookupResponse)
async def get_flight_by_number(
    service: FlightServiceDep,
    before_upstream_call: UpstreamCallGuardDep,
    flight_number: Annotated[str, Query(pattern=FLIGHT_NUMBER_PATTERN)],
) -> FlightLookupResponse:
    return await service.get_flight_by_number(
        flight_number.upper(), before_upstream_call=before_upstream_call
    )
