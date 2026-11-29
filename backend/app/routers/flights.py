from collections.abc import Callable
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Query, Request

from app.config import Settings
from app.core.airports import UnknownAirportError
from app.core.cache import TTLCache
from app.core.rate_limit import ClientRateLimitedError, ClientRateLimits, client_key
from app.models.flight import (
    FlightLookupResponse,
    FlightSnapshot,
    FlightsResponse,
    FlightType,
)
from app.providers.factory import build_provider
from app.services.flight_service import FlightService



def _rate_limits_and_client(request: Request) -> tuple[ClientRateLimits, str]:
    limits: ClientRateLimits = request.app.state.rate_limits
    client = client_key(
        request.client.host if request.client else None,
        request.headers.getlist("x-forwarded-for"),
        limits.trusted_proxy_hops,
    )
    return limits, client


def enforce_request_limit(request: Request) -> None:
    """Counts the request against its client's allowance, and refuses it with
    `ClientRateLimitedError` (a 429) once that is used up.

    It runs for every route on this router and before anything else, so a
    request that is refused costs nothing, and one that goes on to fail
    validation or name an unknown airport is still counted.
    """
    limits, client = _rate_limits_and_client(request)
    retry_after = limits.requests.hit(client)
    if retry_after is not None:
        raise ClientRateLimitedError(retry_after)


def get_upstream_call_guard(request: Request) -> Callable[[], None]:
    """A function the flight service calls just before it starts a provider
    call on this request's behalf.

    It counts the call against the client's much smaller allowance of
    provider calls and raises `ClientRateLimitedError` when that is used up,
    which stops the call being made. Requests served from the cache never
    reach it.
    """
    limits, client = _rate_limits_and_client(request)

    def guard() -> None:
        retry_after = limits.upstream_calls.hit(client)
        if retry_after is not None:
            raise ClientRateLimitedError(retry_after)

    return guard


# The limiter is attached to this router, not to the app, so that routes
# outside /api (a health check, say) are never rate-limited.
router = APIRouter(
    prefix="/api",
    tags=["flights"],
    dependencies=[Depends(enforce_request_limit)],
)

# AviationStack's flight_iata format is typically a 2-3 letter airline code
# followed by a 1-4 digit flight number (e.g. "AA100", "DL2042"), with an
# occasional trailing letter suffix. Validated loosely on purpose.
FLIGHT_NUMBER_PATTERN = "^[A-Za-z]{2,3}[0-9]{1,4}[A-Za-z]?$"


def build_flight_service(settings: Settings, http_client: httpx.AsyncClient) -> FlightService:
    """Builds the service the routes use. Called once, by the app's lifespan,
    with the HTTP client the lifespan owns."""
    provider = build_provider(settings, http_client)
    cache: TTLCache[FlightSnapshot] = TTLCache(
        ttl_seconds=settings.cache_ttl_seconds,
        max_entries=settings.cache_max_entries,
    )
    return FlightService(provider=provider, cache=cache)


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
# place they are mapped to a 502 or 429. The same goes for UnknownAirportError
# (404) and ClientRateLimitedError (429).


@router.get("/flights", response_model=FlightsResponse)
async def get_flights(
    request: Request,
    service: FlightServiceDep,
    before_upstream_call: UpstreamCallGuardDep,
    airport: Annotated[str, Query(pattern="^[A-Za-z]{3}$")],
    flight_type: Annotated[FlightType, Query(alias="type")] = "departures",
) -> FlightsResponse:
    code = airport.upper()
    # Checked here, before the service is involved, so a code that is not a
    # real airport can never cost a provider call.
    if code not in request.app.state.airport_codes:
        raise UnknownAirportError(code)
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
