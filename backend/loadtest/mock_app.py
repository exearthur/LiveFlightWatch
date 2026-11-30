"""The real app, with every upstream call answered in process (LFW-13).

Everything from the HTTP layer down to the provider adapter runs as in
production: rate-limit dependency, airport validation, cache, concurrent-miss
collapsing, AviationStack response parsing and time-zone handling, response
serialization, request logging and counters. Only the network call to
AviationStack is replaced. An `httpx.MockTransport` answers every outbound
request with a 100-flight AviationStack page after
`LOADTEST_UPSTREAM_LATENCY_MS` (default 0).

No request can leave the machine: the transport answers every URL, and the
API key is a dummy that overrides any real one in `.env`. Per-client rate
limits are lifted, because the load generator is a single client.

Run with: uvicorn loadtest.mock_app:app --no-access-log  (from backend/)
"""

import asyncio
import copy
import json
import os
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.main import create_app

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
UPSTREAM_LATENCY_SECONDS = float(os.environ.get("LOADTEST_UPSTREAM_LATENCY_MS", "0")) / 1000
PAGE_SIZE = 100


def _aviationstack_page() -> dict[str, Any]:
    """A full first page, built from the four real ATL rows kept as a test
    fixture, each copy with its own flight number."""
    rows = json.loads((FIXTURE / "aviationstack_atl_departures.json").read_text("utf-8"))["data"]
    data = []
    for index in range(PAGE_SIZE):
        row = copy.deepcopy(rows[index % len(rows)])
        flight = row.setdefault("flight", {})
        flight["iata"] = f"LT{1000 + index}"
        flight["number"] = str(1000 + index)
        flight["codeshared"] = None
        data.append(row)
    return {
        "pagination": {"limit": PAGE_SIZE, "offset": 0, "count": PAGE_SIZE, "total": 4881},
        "data": data,
    }


_PAGE = _aviationstack_page()


async def _upstream(request: httpx.Request) -> httpx.Response:
    if UPSTREAM_LATENCY_SECONDS > 0:
        await asyncio.sleep(UPSTREAM_LATENCY_SECONDS)
    return httpx.Response(200, json=_PAGE)


app = create_app(
    Settings(
        flight_provider="aviationstack",
        aviationstack_api_key="loadtest-dummy-key",
        rate_limit_requests=1_000_000_000,
        rate_limit_upstream_calls=1_000_000_000,
    ),
    http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_upstream)),
)
