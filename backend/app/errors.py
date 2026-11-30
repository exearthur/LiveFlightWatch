"""The one place the app's own errors are turned into HTTP responses.

For a provider failure clients get a fixed, generic message. What actually
went wrong is written to the server log, with API keys redacted, and never to
the response.

The errors a client causes itself (an airport code that does not exist, too
many requests) carry a `code` next to `detail`, so the frontend can tell them
from a provider failure with the same status.
"""

import logging
import math

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.airport_codes import UnknownAirportCodeError
from app.core.rate_limit import ClientRateLimitedError
from app.core.redaction import SecretRedactor
from app.providers.base import ProviderError, RateLimitError

logger = logging.getLogger(__name__)

# The frontend shows its own "quota reached" card for a 429 and prints the
# 502 message under a heading such as "Couldn't load flights", so both are
# written to make sense on their own.
RATE_LIMIT_DETAIL = (
    "The flight-data provider's request limit has been reached. Please try again later."
)
UPSTREAM_FAILURE_DETAIL = (
    "The flight-data provider is unavailable right now. Please try again in a few minutes."
)

# A 429 with this code means "this client is sending too much", as opposed to
# the provider's quota being spent, which is a 429 with no code.
CLIENT_RATE_LIMITED_CODE = "client_rate_limited"
CLIENT_RATE_LIMITED_DETAIL = (
    "Too many requests from your network. Please wait a little and try again."
)
UNKNOWN_AIRPORT_CODE = "unknown_airport"


def register_error_handlers(app: FastAPI, redactor: SecretRedactor) -> None:
    """Maps `ProviderError` (and its `RateLimitError` subclass) raised by any
    route to a 502 (or 429) with a generic body, `UnknownAirportCodeError` to a
    404 and `ClientRateLimitedError` to a 429 with a Retry-After header."""

    async def handle_provider_error(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, RateLimitError):
            status_code, detail, level = 429, RATE_LIMIT_DETAIL, logging.WARNING
        else:
            status_code, detail, level = 502, UPSTREAM_FAILURE_DETAIL, logging.ERROR

        # Providers redact their own key when they build the message; this
        # second pass covers every configured key in case one ever does not.
        # No traceback is logged: it adds nothing for an upstream failure.
        logger.log(
            level,
            "Flight provider failure on %s %s, responding %d: %s",
            request.method,
            request.url.path,
            status_code,
            redactor.redact(str(exc)),
        )
        headers = None
        if isinstance(exc, RateLimitError) and exc.retry_after_seconds is not None:
            headers = {"Retry-After": str(max(1, math.ceil(exc.retry_after_seconds)))}
        return JSONResponse(status_code=status_code, content={"detail": detail}, headers=headers)

    async def handle_unknown_airport(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, UnknownAirportCodeError)
        return JSONResponse(
            status_code=404,
            content={
                "detail": f"No airport with the IATA code {exc.code} is known.",
                "code": UNKNOWN_AIRPORT_CODE,
            },
        )

    async def handle_client_rate_limited(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ClientRateLimitedError)
        # Whole seconds, rounded up so a client that waits exactly this long
        # is let through, and never 0.
        retry_after = max(1, math.ceil(exc.retry_after_seconds))
        return JSONResponse(
            status_code=429,
            content={
                "detail": CLIENT_RATE_LIMITED_DETAIL,
                "code": CLIENT_RATE_LIMITED_CODE,
            },
            headers={"Retry-After": str(retry_after)},
        )

    app.add_exception_handler(ProviderError, handle_provider_error)
    app.add_exception_handler(UnknownAirportCodeError, handle_unknown_airport)
    app.add_exception_handler(ClientRateLimitedError, handle_client_rate_limited)
