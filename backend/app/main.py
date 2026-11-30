from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings
from app.core.http_client import create_http_client, redacted_http_logs
from app.core.observability import (
    AccessLogMiddleware,
    Metrics,
    configure_logging,
    instrument_http_client,
)
from app.core.rate_limit import ClientRateLimits, FixedWindowRateLimiter
from app.core.redaction import SecretRedactor
from app.errors import register_error_handlers
from app.routers.flights import build_flight_service
from app.routers.flights import router as flights_router
from app.routers.health import router as health_router
from app.routers.position import build_position_service
from app.routers.position import router as position_router
from app.routers.weather import build_weather_service
from app.routers.weather import router as weather_router


def create_app(
    settings: Settings,
    http_client_factory: Callable[[], httpx.AsyncClient] = create_http_client,
    rate_limit_clock: Callable[[], float] | None = None,
) -> FastAPI:
    """Builds the application.

    `http_client_factory` is called once, when the app starts, to make the
    HTTP client every upstream call goes through. Tests pass one that
    returns a client with a mocked transport.

    `rate_limit_clock` is the monotonic clock, in seconds, the per-client
    rate limiters measure their windows with. Tests pass one they control.
    """
    redactor = SecretRedactor([settings.aviationstack_api_key, settings.aerodatabox_api_key])

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The log filter goes on before the client exists and comes off
        # after it is closed, so nothing the client logs escapes it.
        with redacted_http_logs(redactor):
            async with http_client_factory() as http_client:
                instrument_http_client(http_client, metrics)
                app.state.http_client = http_client
                app.state.flight_service = build_flight_service(settings, http_client, metrics)
                app.state.weather_service = build_weather_service(settings, http_client)
                app.state.position_service = build_position_service(settings, http_client)
                try:
                    yield
                finally:
                    # Nothing may keep using the client once it is closed.
                    del app.state.position_service
                    del app.state.weather_service
                    del app.state.flight_service
                    del app.state.http_client

    configure_logging(settings.log_level)
    # Built here, not in the lifespan, so /metrics answers from the start.
    metrics = Metrics()

    app = FastAPI(title="LiveFlightWatch API", lifespan=lifespan)
    app.state.metrics = metrics

    # The limiters hold nothing that needs closing, so they are built here,
    # once, instead of in the lifespan.
    app.state.rate_limits = ClientRateLimits(
        requests=FixedWindowRateLimiter(
            limit=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
            max_clients=settings.rate_limit_max_clients,
            clock=rate_limit_clock,
        ),
        upstream_calls=FixedWindowRateLimiter(
            limit=settings.rate_limit_upstream_calls,
            window_seconds=settings.rate_limit_upstream_window_seconds,
            max_clients=settings.rate_limit_max_clients,
            clock=rate_limit_clock,
        ),
        trusted_proxy_hops=settings.trusted_proxy_hops,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_methods=["GET"],
        allow_headers=["*"],
        # Lets the frontend, on another origin, read how long to wait.
        expose_headers=["Retry-After"],
    )
    # Added last, so it is the outermost middleware and times everything.
    app.add_middleware(AccessLogMiddleware, metrics=metrics)

    register_error_handlers(app, redactor)
    app.include_router(health_router)
    app.include_router(flights_router)
    app.include_router(weather_router)
    app.include_router(position_router)
    return app


app = create_app(get_settings())
