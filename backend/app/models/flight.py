from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

FlightStatus = Literal[
    "scheduled", "active", "landed", "cancelled", "diverted", "delayed", "unknown"
]

FlightType = Literal["departures", "arrivals"]


class Airport(BaseModel):
    iata: str
    name: str | None = None


class Flight(BaseModel):
    flight_number: str
    airline: str | None = None
    origin: Airport
    destination: Airport
    # The three times are instants (points on the UTC timeline), never
    # airport wall-clock values. A time the provider did not give, or one
    # that could not be placed on the timeline, is None.
    scheduled_time: datetime | None = None
    estimated_time: datetime | None = None
    actual_time: datetime | None = None
    status: FlightStatus = "unknown"
    terminal: str | None = None
    gate: str | None = None
    # The zone to show the times in: that of the airport they belong to (the
    # origin on a departures board or a flight-number lookup, the destination
    # on an arrivals board). An IANA name such as "America/New_York", or a
    # fixed offset such as "-05:00" when the provider gives only an offset.
    # None when the provider does not say; clients then fall back to the
    # viewer's own zone.
    timezone: str | None = None
    # The ICAO flight designator the aircraft uses as its radio callsign
    # ("DAL27" for DL27), which is how live-position services identify it.
    # For a codeshare it is the operating flight's, not the one sold. None
    # when the provider does not give it.
    callsign: str | None = None


@dataclass(frozen=True)
class FlightPage:
    """What a provider returns for an airport board: the flights it sent, and
    whether that is all of them.

    AviationStack answers with one page of at most 100 rows and says how many
    match in total; a busy hub has thousands. Fetching every page would spend
    the monthly quota in one search, so the app shows the first page and says
    it is partial instead (backend/README.md has the measurements).
    """

    flights: list[Flight]
    # True when the provider holds more matching flights than it sent.
    truncated: bool = False
    # How many flights the provider says match, when it says. Counts every
    # listing, codeshares included, so it is an upper bound on distinct
    # departures or arrivals.
    total_available: int | None = None


@dataclass(frozen=True)
class FlightSnapshot:
    """One provider result together with the moment it was fetched.

    This is the unit FlightService caches, so a response served from cache
    reports the age of its data rather than the time of the request. Not part
    of the API: the response models below copy what they need from it.
    """

    flights: list[Flight]
    fetched_at: datetime
    truncated: bool = False
    total_available: int | None = None


class FlightsResponse(BaseModel):
    airport: str
    type: FlightType
    fetched_at: datetime
    cached: bool
    flights: list[Flight]
    # True when the provider had more flights than it sent, so `flights` is
    # only the first page; `total_available` is its count when it gives one.
    truncated: bool = False
    total_available: int | None = None
    # True when this is expired data, served because the provider is refusing
    # calls (its rate limit was hit). `fetched_at` is still the real fetch time.
    stale: bool = False
    # When asking again can first return newer data: the moment the cache entry
    # expires, or for stale data the end of the provider cooldown. Clients
    # poll at this time instead of on a fixed interval.
    expires_at: datetime


class FlightLookupResponse(BaseModel):
    """Response shape for a direct flight-number lookup (as opposed to an
    airport departures/arrivals search). Mirrors FlightsResponse but keyed
    by flight number instead of airport/type, since a lookup isn't tied to
    either."""

    flight_number: str
    fetched_at: datetime
    cached: bool
    flights: list[Flight]
    # As on FlightsResponse.
    stale: bool = False
    expires_at: datetime
