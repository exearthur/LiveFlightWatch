from abc import ABC, abstractmethod

from app.models.flight import Flight, FlightPage, FlightType


class ProviderError(Exception):
    """Raised when the upstream flight-data provider fails or returns
    something the adapter can't make sense of.

    The message is for the server log only. It is never sent to a client
    (app/errors.py answers with a fixed, generic message), and it must not
    contain an API key: a provider that puts upstream text in it (a response
    body, an exception string, a URL) passes that text through its
    `SecretRedactor` first.
    """


class RateLimitError(ProviderError):
    """Raised when the upstream provider reports its rate limit or usage
    quota has been exceeded, so callers can surface a distinct, actionable
    message instead of a generic upstream failure.

    `retry_after_seconds`, when set, is how long the app will refuse to call
    the provider again; the error handler sends it as a Retry-After header.
    """

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class FlightProvider(ABC):
    @abstractmethod
    async def get_flights(self, airport: str, flight_type: FlightType) -> FlightPage:
        """The airport's board. A provider that pages its results returns the
        first page and marks it `truncated` when more exist."""
        raise NotImplementedError

    @abstractmethod
    async def get_flight_by_number(self, flight_number: str) -> list[Flight]:
        raise NotImplementedError
