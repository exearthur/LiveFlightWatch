"""Dependencies shared by the /api routers: the per-client rate limits.

Every /api router lists `enforce_request_limit` in its `dependencies`, so it
runs before anything else on each request. The limits are attached to the
routers rather than the app so that routes outside /api (a health check, say)
are never limited.
"""

from collections.abc import Callable

from fastapi import Request

from app.core.rate_limit import ClientRateLimitedError, ClientRateLimits, client_key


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

    It runs for every route on the /api routers and before anything else, so a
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
