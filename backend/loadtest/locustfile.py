"""Locust scenarios for the airport-board endpoint (LFW-13).

Run against `loadtest.mock_app`, normally through `loadtest/run_load_test.py`,
which also sets the cache TTL each scenario needs.

- `CacheHitUser` asks for one board over and over. After the first request
  every answer comes from the cache.
- `CacheMissUser` walks through every known airport code, in both
  directions, with no two users asking for the same board at once. Run it
  with `CACHE_TTL_SECONDS=0`, so every request misses and reaches the
  (mocked) provider.

Users send their next request as soon as the last one is answered.
"""

import itertools
import json
from pathlib import Path

from locust import FastHttpUser, constant, task

_AIRPORTS = sorted(
    json.loads(
        (Path(__file__).resolve().parent.parent / "app" / "data" / "airports.json").read_text(
            "utf-8"
        )
    )
)
# Shared by every user in this process (they are greenlets), so each request
# takes the next board.
_BOARDS = itertools.cycle(
    [(code, direction) for code in _AIRPORTS for direction in ("departures", "arrivals")]
)


class CacheHitUser(FastHttpUser):
    wait_time = constant(0)

    @task
    def cached_board(self) -> None:
        self.client.get("/api/flights?airport=JFK&type=departures", name="cache hit")


class CacheMissUser(FastHttpUser):
    wait_time = constant(0)

    @task
    def uncached_board(self) -> None:
        code, direction = next(_BOARDS)
        self.client.get(f"/api/flights?airport={code}&type={direction}", name="cache miss")
