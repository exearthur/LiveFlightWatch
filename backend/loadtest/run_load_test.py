"""Runs the LFW-13 load test and prints the results as a Markdown table.

For each scenario this starts a fresh `uvicorn loadtest.mock_app:app` (one
process, as on Render), waits for /healthz, runs Locust headless against it,
reads Locust's stats CSV, and checks the app's own /metrics counters agree
that the requests were cache hits or misses as intended. No request leaves
the machine (see mock_app.py).

From backend/, with requirements-dev.txt and loadtest/requirements.txt
installed:

    python loadtest/run_load_test.py
    python loadtest/run_load_test.py --users 50 --duration 60
"""

import argparse
import csv
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
LOCUSTFILE = BACKEND / "loadtest" / "locustfile.py"


@dataclass(frozen=True)
class Scenario:
    name: str
    user_class: str
    cache_ttl_seconds: int
    upstream_latency_ms: int
    expect: str  # "hit" or "miss"


SCENARIOS = (
    Scenario("cache hit", "CacheHitUser", 300, 0, "hit"),
    Scenario("cache miss, upstream answers instantly", "CacheMissUser", 0, 0, "miss"),
    Scenario("cache miss, upstream takes 200 ms", "CacheMissUser", 0, 200, "miss"),
)


@dataclass(frozen=True)
class Result:
    scenario: Scenario
    requests: int
    failures: int
    rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    counters: dict[str, int]


def _get(url: str, timeout: float = 5) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 (localhost)
        return response.read()


def _wait_for_health(base: str, deadline_seconds: float = 30) -> None:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        try:
            if json.loads(_get(f"{base}/healthz", timeout=1)) == {"status": "ok"}:
                return
        except OSError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"server at {base} did not become healthy")


def run_scenario(scenario: Scenario, args: argparse.Namespace, out_dir: Path) -> Result:
    base = f"http://127.0.0.1:{args.port}"
    env = {
        **os.environ,
        "AVIATIONSTACK_API_KEY": "loadtest-dummy-key",
        "CACHE_TTL_SECONDS": str(scenario.cache_ttl_seconds),
        "LOADTEST_UPSTREAM_LATENCY_MS": str(scenario.upstream_latency_ms),
        "LOG_LEVEL": "INFO",
    }
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "loadtest.mock_app:app",
            "--port",
            str(args.port),
            "--no-access-log",
        ],
        cwd=BACKEND,
        env=env,
        # The app logs a JSON line per request, as in production; the cost of
        # writing them is part of what is measured, the lines themselves not.
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_health(base)
        if scenario.expect == "hit":
            _get(f"{base}/api/flights?airport=JFK&type=departures")  # fill the cache
        prefix = out_dir / scenario.user_class
        subprocess.run(
            [
                sys.executable,
                "-m",
                "locust",
                "-f",
                str(LOCUSTFILE),
                scenario.user_class,
                "--headless",
                "--only-summary",
                "--host",
                base,
                "--users",
                str(args.users),
                "--spawn-rate",
                str(args.users),
                "--run-time",
                f"{args.duration}s",
                "--csv",
                str(prefix),
            ],
            cwd=BACKEND,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        counters = json.loads(_get(f"{base}/metrics"))["counters"]
    finally:
        server.terminate()
        server.wait(timeout=10)

    with open(f"{prefix}_stats.csv", newline="", encoding="utf-8") as handle:
        row = next(r for r in csv.DictReader(handle) if r["Name"] == "Aggregated")
    result = Result(
        scenario=scenario,
        requests=int(row["Request Count"]),
        failures=int(row["Failure Count"]),
        rps=float(row["Requests/s"]),
        p50_ms=float(row["50%"]),
        p95_ms=float(row["95%"]),
        p99_ms=float(row["99%"]),
        counters=counters,
    )
    _check(result)
    return result


def _check(result: Result) -> None:
    """The app's own counters must agree with what the scenario is meant to
    measure, or the numbers are not what they claim to be."""
    hits = result.counters.get("flights.cache_hits", 0)
    misses = result.counters.get("flights.cache_misses", 0)
    if result.scenario.expect == "hit":
        # One miss: the warm-up request.
        ok = misses == 1 and hits >= result.requests
    else:
        ok = hits == 0 and misses >= result.requests
    if not ok or result.failures:
        raise RuntimeError(
            f"{result.scenario.name}: {result.failures} failures, counters {result.counters}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--users", type=int, default=50, help="concurrent users (default 50)")
    parser.add_argument("--duration", type=int, default=30, help="seconds per scenario")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        results = [run_scenario(s, args, Path(tmp)) for s in SCENARIOS]

    print(f"\n{args.users} users, {args.duration} s per scenario, one uvicorn process")
    print(f"{platform.platform()}, {platform.processor()}, Python {platform.python_version()}\n")
    print("| Path | Requests | Requests/s | p50 | p95 | p99 | Failures |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for r in results:
        print(
            f"| {r.scenario.name} | {r.requests:,} | {r.rps:,.0f} | {r.p50_ms:.0f} ms "
            f"| {r.p95_ms:.0f} ms | {r.p99_ms:.0f} ms | {r.failures} |"
        )
    print("\nApp counters per scenario (/metrics):")
    for r in results:
        keys = ("flights.cache_hits", "flights.cache_misses", "upstream.calls")
        print(f"- {r.scenario.name}: " + ", ".join(f"{k}={r.counters.get(k, 0):,}" for k in keys))


if __name__ == "__main__":
    main()
