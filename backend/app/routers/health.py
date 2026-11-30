"""Routes for the host and for operators, outside /api.

They are not on the /api routers, so LFW-5's per-client limits never apply:
the host's health check must not be refused for polling too often.
"""

from typing import Any

from fastapi import APIRouter, Request

from app.core.observability import Metrics

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """The process is up and serving. Calls no upstream, so a provider that
    is down or out of quota never makes the host restart the app."""
    return {"status": "ok"}


@router.get("/metrics")
async def metrics(request: Request) -> dict[str, Any]:
    """Counters since the process started: requests, cache hits and misses,
    upstream calls and their latency, and 429s."""
    collected: Metrics = request.app.state.metrics
    return collected.snapshot()
