import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from functools import partial

from app.core.cache import TTLCache
from app.core.observability import Metrics, note_request
from app.models.flight import (
    FlightLookupResponse,
    FlightPage,
    FlightSnapshot,
    FlightsResponse,
    FlightType,
)
from app.providers.base import FlightProvider, RateLimitError

logger = logging.getLogger(__name__)

DEFAULT_COOLDOWN_SECONDS = 900


class FlightService:
    """Serves flight data from the provider through a TTL cache.

    The cache holds ``FlightSnapshot`` records, so the time a result was
    fetched travels with it and a cache hit reports that time, not the time
    of the request.

    Requests that miss the cache for the same key at the same time share one
    provider call instead of each making their own (see ``_get_snapshot``).
    Like the cache, this only holds within one process.

    ``clock`` supplies the wall-clock time stamped on each fetch. It defaults
    to the current UTC time and exists so tests can control it. It is
    separate from the cache's own monotonic clock, which only decides expiry.

    When the provider reports its rate limit or quota (``RateLimitError``),
    the service stops calling it for ``cooldown_seconds``, measured on
    ``monotonic`` (``time.monotonic`` by default; tests pass their own).
    While it is refusing, or right after the refusal, a request whose entry
    has expired gets that expired snapshot back marked ``stale``; one with
    nothing cached gets a ``RateLimitError`` carrying the seconds left, which
    the API sends as a 429 with Retry-After. Before LFW-3 each new visitor
    triggered another failed provider call.
    """

    def __init__(
        self,
        provider: FlightProvider,
        cache: TTLCache[FlightSnapshot],
        clock: Callable[[], datetime] | None = None,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        monotonic: Callable[[], float] | None = None,
        metrics: Metrics | None = None,
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._clock = clock
        self._cooldown_seconds = cooldown_seconds
        self._monotonic = monotonic
        # Counts cache hits, misses, stale answers and provider rate limits.
        self._metrics = metrics if metrics is not None else Metrics()
        # When, on the monotonic clock, the provider may be called again.
        self._cooldown_until: float | None = None
        # The provider call currently running for each cache key, if any.
        self._in_flight: dict[str, asyncio.Task[FlightSnapshot]] = {}

    async def get_flights(
        self,
        airport: str,
        flight_type: FlightType,
        before_upstream_call: Callable[[], None] | None = None,
    ) -> FlightsResponse:
        snapshot, cached, stale = await self._get_snapshot(
            f"{airport}:{flight_type}",
            lambda: self._provider.get_flights(airport, flight_type),
            before_upstream_call,
        )
        return FlightsResponse(
            airport=airport,
            type=flight_type,
            fetched_at=snapshot.fetched_at,
            cached=cached,
            flights=snapshot.flights,
            truncated=snapshot.truncated,
            total_available=snapshot.total_available,
            stale=stale,
            expires_at=self._expires_at(snapshot, stale),
        )

    async def get_flight_by_number(
        self,
        flight_number: str,
        before_upstream_call: Callable[[], None] | None = None,
    ) -> FlightLookupResponse:
        snapshot, cached, stale = await self._get_snapshot(
            f"lookup:{flight_number}",
            partial(self._lookup_page, flight_number),
            before_upstream_call,
        )
        return FlightLookupResponse(
            flight_number=flight_number,
            fetched_at=snapshot.fetched_at,
            cached=cached,
            flights=snapshot.flights,
            stale=stale,
            expires_at=self._expires_at(snapshot, stale),
        )

    def _expires_at(self, snapshot: FlightSnapshot, stale: bool) -> datetime:
        """When asking again can first return newer data than ``snapshot``.

        Fresh data expires one cache TTL after it was fetched: the cache stores
        it the moment the fetch completes, which is also when ``fetched_at`` is
        stamped. Stale data has expired already, and nothing newer can arrive
        before the provider cooldown ends.
        """
        if stale:
            return self._now() + timedelta(seconds=self._cooldown_remaining() or 0)
        return snapshot.fetched_at + timedelta(seconds=self._cache.ttl_seconds)

    async def _get_snapshot(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[FlightPage]],
        before_upstream_call: Callable[[], None] | None = None,
    ) -> tuple[FlightSnapshot, bool, bool]:
        """Return the snapshot for ``cache_key``, whether it came from cache,
        and whether it is stale (expired, served because the provider is
        refusing calls; see the class docstring).

        On a miss the caller joins the fetch already running for the key, or
        starts one when there is none, so requests that overlap on a cold key
        cost a single provider call. Everyone who shared that call gets its
        snapshot, and so the same ``fetched_at``, reported as not cached; if
        it failed, everyone gets its exception.

        ``before_upstream_call`` is called only when this request is the one
        that starts a provider call, just before it does: not on a cache hit
        and not when joining a call already running. If it raises, no call
        is started and the exception reaches this caller alone.
        """
        cached_snapshot = self._cache.get(cache_key)
        if cached_snapshot is not None:
            self._metrics.increment("flights.cache_hits")
            note_request(cache="hit")
            return cached_snapshot, True, False
        self._metrics.increment("flights.cache_misses")
        note_request(cache="miss")

        task = self._in_flight.get(cache_key)
        # A finished task can still be listed for an instant, until its done
        # callback runs. Joining it would hand this request an old outcome.
        if task is None or task.done():
            remaining = self._cooldown_remaining()
            if remaining is not None:
                # Checked before the per-client guard: a request the app
                # will not forward costs the client none of its allowance.
                return self._stale_or_refuse(cache_key, remaining, "Provider cooling down")
            if before_upstream_call is not None:
                before_upstream_call()
            task = self._start_fetch(cache_key, fetch)
        # wait() leaves the task running if this caller is cancelled (awaiting
        # the task directly would cancel it for everyone), and unlike shield()
        # it never logs the task's failure on a cancelled caller's behalf.
        await asyncio.wait([task])
        try:
            return task.result(), False, False
        except RateLimitError as exc:
            reason = str(exc)
        # Outside the except block, so the error a waiter gets has nothing
        # chained onto it. _fetch_snapshot has started the cooldown already.
        remaining = self._cooldown_remaining() or self._cooldown_seconds
        return self._stale_or_refuse(cache_key, remaining, reason)

    def _stale_or_refuse(
        self, cache_key: str, retry_after: float, reason: str
    ) -> tuple[FlightSnapshot, bool, bool]:
        """The expired snapshot for ``cache_key``, marked stale, or a
        ``RateLimitError`` telling the client how long to wait when there is
        none."""
        stale = self._cache.get_stale(cache_key)
        if stale is not None:
            self._metrics.increment("flights.stale_served")
            note_request(cache="stale")
            return stale, True, True
        raise RateLimitError(reason, retry_after_seconds=retry_after)

    def _cooldown_remaining(self) -> float | None:
        """Seconds until the provider may be called again, or None if it may
        be called now."""
        if self._cooldown_until is None:
            return None
        remaining = self._cooldown_until - self._monotonic_now()
        if remaining <= 0:
            self._cooldown_until = None
            return None
        return remaining

    def _start_fetch(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[FlightPage]],
    ) -> asyncio.Task[FlightSnapshot]:
        """Start the provider call for ``cache_key`` in a task of its own.

        The fetch belongs to no single request: it carries on, and fills the
        cache, even if the request that started it is cancelled.
        """
        task = asyncio.create_task(self._fetch_snapshot(cache_key, fetch))
        self._in_flight[cache_key] = task
        task.add_done_callback(partial(self._forget_fetch, cache_key))
        return task

    async def _fetch_snapshot(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[FlightPage]],
    ) -> FlightSnapshot:
        """Await ``fetch`` and cache its result with the time it completed.

        A failure propagates to the callers waiting on the task and nothing
        is cached.
        """
        try:
            page = await fetch()
        except RateLimitError:
            self._metrics.increment("provider.rate_limited")
            self._cooldown_until = self._monotonic_now() + self._cooldown_seconds
            logger.warning(
                "Flight provider rate limit hit; no calls to it for %ss, serving stale data",
                self._cooldown_seconds,
            )
            raise
        snapshot = FlightSnapshot(
            flights=page.flights,
            fetched_at=self._now(),
            truncated=page.truncated,
            total_available=page.total_available,
        )
        self._cache.set(cache_key, snapshot)
        return snapshot

    def _forget_fetch(self, cache_key: str, task: asyncio.Task[FlightSnapshot]) -> None:
        """Drop a finished fetch, however it ended: result, error or cancelled."""
        # Only if the key still points at this task: a newer fetch may have
        # replaced it between the task finishing and this callback running.
        if self._in_flight.get(cache_key) is task:
            del self._in_flight[cache_key]
        if not task.cancelled():
            # Callers read a failure from the task themselves. When they were
            # all cancelled first nobody does, and asyncio would report "Task
            # exception was never retrieved"; reading it here prevents that.
            task.exception()

    async def _lookup_page(self, flight_number: str) -> FlightPage:
        # A flight number matches a handful of rows at most, so a lookup is
        # never paged; wrapping it lets both kinds share one fetch path.
        return FlightPage(flights=await self._provider.get_flight_by_number(flight_number))

    def _monotonic_now(self) -> float:
        return time.monotonic() if self._monotonic is None else self._monotonic()

    def _now(self) -> datetime:
        return datetime.now(timezone.utc) if self._clock is None else self._clock()
