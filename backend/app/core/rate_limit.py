"""Per-client rate limiting for the API routes.

Two things live here: working out which client a request came from when the
app sits behind reverse proxies (`client_key`), and counting what each client
does (`FixedWindowRateLimiter`). Like the cache, the counts are held in this
process only.
"""

import ipaddress
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# Used when the server reports no peer address at all, so those requests
# share one allowance instead of escaping the limit.
UNKNOWN_CLIENT = "unknown"

# An IPv6 customer is normally handed a whole /64, so the limit applies to the
# /64. Counting single addresses would let one machine walk through 2^64 keys.
_IPV6_CLIENT_PREFIX = 64


class ClientRateLimitedError(Exception):
    """This client has used up one of its allowances.

    Not to be confused with `app.providers.base.RateLimitError`, which means
    the upstream provider's quota is spent for everyone.
    """

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__(
            f"Client rate limit exceeded; retry in {retry_after_seconds:.0f}s"
        )
        self.retry_after_seconds = retry_after_seconds


def _normalise_address(address: str) -> str | None:
    """The key to count `address` under, or None if it is not an IP address."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        host_bits = 128 - _IPV6_CLIENT_PREFIX
        prefix = ipaddress.IPv6Address((int(ip) >> host_bits) << host_bits)
        return f"{prefix}/{_IPV6_CLIENT_PREFIX}"
    return str(ip)


def client_key(
    peer_address: str | None,
    forwarded_for: Sequence[str],
    trusted_proxy_hops: int,
) -> str:
    """Identifies the client behind a request, for rate limiting.

    `peer_address` is the address the connection came from and
    `forwarded_for` the values of the request's X-Forwarded-For headers.

    X-Forwarded-For is a list every proxy appends to: each adds the address
    it received the request from. The client can put anything it likes at
    the front, so only the entries added by our own proxies mean anything.
    With `trusted_proxy_hops` proxies in front of the app those are the last
    that many entries, and the first of them is the client as the outermost
    proxy saw it. Everything to its left is ignored.

    With 0 trusted hops the header is ignored altogether and the peer address
    is used. The peer address is also the fallback when the header is shorter
    than the trusted chain or the entry is not an IP address: the request did
    not come through the proxies as configured, so nothing in the header can
    be relied on.
    """
    peer = (
        _normalise_address(peer_address) if peer_address else None
    ) or UNKNOWN_CLIENT
    if trusted_proxy_hops <= 0:
        return peer
    entries = [entry.strip() for value in forwarded_for for entry in value.split(",")]
    if len(entries) < trusted_proxy_hops:
        return peer
    return _normalise_address(entries[-trusted_proxy_hops]) or peer


@dataclass
class _Window:
    ends_at: float
    count: int


class FixedWindowRateLimiter:
    """Allows each key `limit` hits per window of `window_seconds`.

    A key's window opens on its first hit and closes `window_seconds` later;
    the hit after that opens a new one. A refused hit is not counted, so
    retrying early neither helps nor extends the wait.

    Memory is bounded: at most `max_clients` keys are tracked. Windows that
    have closed are dropped whenever a new key arrives. If the table is still
    full, the window closest to closing is dropped to make room, which costs
    that client's count: under a flood of distinct clients the limiter gets
    more lenient instead of growing.

    `clock` returns seconds from a monotonic source and defaults to
    `time.monotonic`. It exists so tests can move time without sleeping.
    """

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        max_clients: int,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        if window_seconds <= 0:
            raise ValueError(f"window_seconds must be positive, got {window_seconds}")
        if max_clients < 1:
            raise ValueError(f"max_clients must be at least 1, got {max_clients}")
        self._limit = limit
        self._window_seconds = window_seconds
        self._max_clients = max_clients
        self._clock = clock
        # Every window lasts the same time, so insertion order is also the
        # order the windows close in: the oldest is always first.
        self._windows: OrderedDict[str, _Window] = OrderedDict()

    def __len__(self) -> int:
        """Number of keys currently tracked."""
        return len(self._windows)

    def hit(self, key: str) -> float | None:
        """Counts one hit for `key`.

        Returns None when the hit is within the limit. Otherwise the hit is
        refused and the return value is the number of seconds until the
        key's window closes.
        """
        now = time.monotonic() if self._clock is None else self._clock()
        window = self._windows.get(key)
        if window is not None and now >= window.ends_at:
            del self._windows[key]
            window = None
        if window is None:
            self._make_room(now)
            self._windows[key] = _Window(ends_at=now + self._window_seconds, count=1)
            return None
        if window.count >= self._limit:
            return window.ends_at - now
        window.count += 1
        return None

    def _make_room(self, now: float) -> None:
        """Drops closed windows, then live ones if the table is still full."""
        while self._windows:
            oldest = next(iter(self._windows.values()))
            if now < oldest.ends_at and len(self._windows) < self._max_clients:
                break
            self._windows.popitem(last=False)


@dataclass
class ClientRateLimits:
    """The limits applied to each client of the API, and how to identify one.

    `requests` counts every request to an API route. `upstream_calls` counts
    only the requests that make the app call the flight-data provider, which
    is what spends the provider's quota; a request answered from the cache
    does not touch it.
    """

    requests: FixedWindowRateLimiter
    upstream_calls: FixedWindowRateLimiter
    trusted_proxy_hops: int
