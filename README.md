# LiveFlightWatch

A universal flight tracker — live departures and arrivals for any airport worldwide, plus lookup by flight number. No waiting on the slow board at the gate.

**Live:** [live-flight-watch.vercel.app](https://live-flight-watch.vercel.app)

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ ✈ LiveFlightWatch        Flights   About   Contact           ☾   ★ Favorites │
├──────────────────────────────────────────────────────────────────────────────┤
│  [ By airport ] [ By flight # ]                                              │
│  Airport: [ JFK ]  📍 Use my location     ( Departures | Arrivals )   ☆ Save  │
│  Recent: LHR · SFO · ORD                                                     │
│  Airline: [ All ▾ ]   Status: [ All ▾ ]   Destination: [ london      ]       │
│                                                   Updated 12s ago  ⟳ Refresh  │
│ ┌──────────┬─────────────────┬──────────────┬───────┬──────┬──────┬─────────┐ │
│ │ Flight   │ Airline         │ Destination  │ Sched │ Est  │ Gate │ Status  │ │
│ ├──────────┼─────────────────┼──────────────┼───────┼──────┼──────┼─────────┤ │
│ │ BA112    │ British Airways │ LHR London   │ 18:30 │18:52 │ B24  │ delayed │ │
│ │ VS4      │ Virgin Atlantic │ LHR London   │ 19:10 │19:10 │ B31  │ sched.  │ │
│ └──────────┴─────────────────┴──────────────┴───────┴──────┴──────┴─────────┘ │
└──────────────────────────────────────────────────────────────────────────────┘
   URL: /?airport=JFK&destination=london   ← every filter lives in the URL
```

*(Illustrative sketch of the Flights page's controls and columns. The live site draws the board as a split-flap departure board, and clicking a row opens the flight in a cockpit drawer.)*

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [Architecture](#architecture)
  - [System overview](#system-overview)
  - [Lifecycle of a search](#lifecycle-of-a-search)
  - [Backend: provider-adapter layers](#backend-provider-adapter-layers)
  - [Caching](#caching)
  - [Error handling and the rate-limit state](#error-handling-and-the-rate-limit-state)
  - [Frontend: where state lives](#frontend-where-state-lives)
- [Decision log](#decision-log)
- [Measured behaviour](#measured-behaviour)
- [API reference](#api-reference)
- [Flight-data provider](#flight-data-provider)
- [Project structure](#project-structure)
- [Testing and CI](#testing-and-ci)
- [Deployment](#deployment)
- [Extending the project](#extending-the-project)

## Features

- Live departures/arrivals for any airport by IATA code (e.g. `JFK`, `LHR`), on a split-flap departure board
- Flight number lookup (e.g. `AA100`) as an alternative search mode
- A cockpit view for any flight: live aircraft position on a map while it is airborne, aircraft photo, and weather (METAR) at both ends
- Filter results by airline, status and destination (code, airport name or city)
- "Use my location" picks the nearest airport via browser geolocation
- Favorites and saved flights, kept in the browser; recently searched airports for quick re-access
- Times shown in the airport's own local time with a zone label (e.g. `10:45 PM EST`), whichever zone you view from
- Refreshes when the backend says its data has expired, not on a fixed timer
- Says so when the provider sent only part of a busy airport's list, and when it is showing the last known data because the provider's quota is spent
- Light/dark mode; searches are shareable via URL (filters sync to query params) and support browser back/forward

## Quick start

You need Python 3.12+, Node.js, and a free API key from [aviationstack.com](https://aviationstack.com/).

**1. Backend** (terminal 1)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate   # .venv\Scripts\activate on Windows
pip install -r requirements-dev.txt   # runtime deps plus pytest, ruff and mypy
cp .env.example .env      # then set AVIATIONSTACK_API_KEY
uvicorn app.main:app --reload --port 8000
```

Interactive API docs: <http://localhost:8000/docs>. Dependencies are pinned to exact versions: `requirements.txt` holds what the app needs to run and is all the Docker image installs; `requirements-dev.txt` adds the test and lint tools.

**2. Frontend** (terminal 2)

```bash
cd frontend
npm install
cp .env.example .env      # VITE_API_URL defaults to http://localhost:8000
npm run dev
```

## Architecture

### System overview

```mermaid
flowchart LR
    User(["Browser"])

    subgraph Vercel
        FE["React SPA<br/>(Vite build)"]
    end

    subgraph Render["Render (one process)"]
        API["FastAPI backend<br/>validation · per-client limits<br/>TTL caches · JSON logs · /metrics"]
    end

    AS[("AviationStack<br/>(or AeroDataBox)")]
    WX[("aviationweather.gov<br/>METAR")]
    ADSB[("adsb.lol<br/>live positions")]
    IMG[("planespotters.net · pics.avs.io<br/>photos, airline logos")]
    LS[("localStorage<br/>favorites, saved flights,<br/>recents, theme")]
    GEO["Browser Geolocation"]

    User --> FE
    FE -- "/api/flights · /api/flights/lookup<br/>/api/weather · /api/position · /api/airports" --> API
    API -- "HTTPS + key" --> AS
    API --> WX
    API --> ADSB
    FE --> IMG
    FE <--> LS
    FE <--> GEO
```

Every upstream call from the backend goes through one shared `httpx.AsyncClient`, created and closed by the app's lifespan. Its event hooks log each call's status and latency, and its log filter strips API keys.

### Lifecycle of a search

What happens when someone types `JFK` into the airport box:

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant P as Flights page
    participant Q as TanStack Query<br/>(useFlights)
    participant R as Router<br/>(routers/flights.py)
    participant S as FlightService
    participant C as TTLCache
    participant A as AviationStackProvider
    participant X as AviationStack

    U->>P: types "JFK"
    P->>P: write ?airport=JFK to the URL
    P->>Q: useFlights("JFK", "departures")
    Q->>R: GET /api/flights?airport=JFK&type=departures
    R->>R: per-client request limit (429 if over)
    R->>R: 3 letters? in the airport table? (422 / 404)
    R->>S: get_flights("JFK", "departures")
    S->>C: get("JFK:departures")
    alt cache hit
        C-->>S: FlightSnapshot
        S-->>R: FlightsResponse(cached=true)
    else miss, provider cooling down after a rate limit
        S->>C: get_stale("JFK:departures")
        S-->>R: stale=true (or 429 + Retry-After if nothing cached)
    else miss
        Note over S: concurrent misses for the key share this one call
        S->>A: get_flights("JFK", "departures")
        A->>X: GET /v1/flights?dep_iata=JFK
        X-->>A: first page (100 rows) + pagination
        A->>A: normalize → FlightPage (truncated if total > page)
        A-->>S: FlightPage
        S->>C: set("JFK:departures", snapshot)
        S-->>R: FlightsResponse(cached=false)
    end
    R-->>Q: 200 JSON with fetched_at and expires_at
    Q-->>P: data
    P->>P: apply airline / status / destination filters client-side
    P-->>U: render the board
    Note over Q: refetches just after expires_at
```

Airline, status and destination filters are applied **in the browser** (`lib/flightFilters.ts`) on the already-fetched list. Changing them never triggers a new API call.

### Backend: provider-adapter layers

The request path is `routers/flights.py` → `services/flight_service.py` → `providers/*`. Each layer knows only about the one below it through a narrow interface.

```mermaid
classDiagram
    direction LR
    class Router {
        GET /api/flights
        GET /api/flights/lookup
        validates input
        enforce_request_limit
    }
    class FlightService {
        -provider: FlightProvider
        -cache: TTLCache
        -cooldown_until
        +get_flights(airport, type) FlightsResponse
        +get_flight_by_number(num) FlightLookupResponse
    }
    class FlightProvider {
        <<abstract>>
        +get_flights(airport, type) FlightPage
        +get_flight_by_number(num) list~Flight~
    }
    class AviationStackProvider {
        -_fetch(params)
        -_to_flight(raw, type) Flight
    }
    class AeroDataBoxProvider {
        -_fetch(url, params)
        -_to_flight(...) Flight
    }
    class TTLCache~T~ {
        +get(key) T | None
        +get_stale(key) T | None
        +set(key, value)
    }
    Router --> FlightService
    FlightService --> FlightProvider
    FlightService --> TTLCache
    FlightProvider <|-- AviationStackProvider
    FlightProvider <|-- AeroDataBoxProvider
```

| Layer | File | Responsibility |
|-------|------|----------------|
| Router | `backend/app/routers/flights.py` | Validates query params, checks the code against the airport table, gets the service the lifespan built (`get_flight_service`) |
| Limits | `backend/app/routers/dependencies.py`, `core/rate_limit.py` | Per-client request and provider-call allowances on every `/api` route |
| Errors | `backend/app/errors.py` | The one place exceptions become status codes, with fixed messages and redacted logs |
| Service | `backend/app/services/flight_service.py` | Cache → provider → cache, concurrent-miss collapsing, rate-limit cooldown and stale fallback, `fetched_at` / `expires_at` |
| Provider interface | `backend/app/providers/base.py`, `factory.py` | `FlightProvider` ABC, `ProviderError` / `RateLimitError`, and `FLIGHT_PROVIDER` picking the adapter |
| Providers | `backend/app/providers/aviationstack.py`, `aerodatabox.py` | Call the API and normalize its payload |
| Models | `backend/app/models/flight.py` | Pydantic `Flight`, `FlightPage`, `FlightsResponse`, `FlightLookupResponse` (mirrored in `frontend/src/types/flight.ts`) |
| Cache | `backend/app/core/cache.py` | Generic in-process TTL cache with an LRU size bound |
| Observability | `backend/app/core/observability.py`, `routers/health.py` | JSON logs, the request-log middleware, upstream-call hooks, counters, `/healthz` and `/metrics` |

**What normalization does** (`AviationStackProvider._to_flight`):

- Picks the departure leg for departures and the arrival leg for arrivals, so `terminal`, `gate` and times refer to *your* airport. Flight-number lookups use the departure leg.
- Turns each time into a real UTC instant. AviationStack labels local wall-clock times as `+00:00`, so the digits are read in the leg's own airport zone ([details](backend/README.md#provider-time-formats)).
- Marks a `scheduled`/`active` flight as **`delayed`** when its leg delay is over 15 minutes, and maps unknown upstream statuses (e.g. `incident`) to `unknown`.
- Replaces AviationStack's placeholder strings (`"empty"`, `"N/A"`, `"unknown"`, …) with `null`.
- Fills `callsign` from the operating flight, so a codeshare's live position can be found.

### Caching

- Key format: `"{AIRPORT}:{type}"` (e.g. `JFK:departures`) or `"lookup:{FLIGHT}"` (e.g. `lookup:AA100`).
- Default TTL: 300 s (`CACHE_TTL_SECONDS`). At most `CACHE_MAX_ENTRIES` (256) results are kept. When the cache is full, an expired entry is evicted first, or else the least recently used one.
- Requests that miss on the same key at the same time share **one** provider call.
- Each response carries `expires_at`, and the frontend refetches just after it. An open board therefore makes one request per TTL, and only the first viewer's request after expiry reaches the provider: `3600 / TTL` provider calls an hour, 12 at the default, however many people are watching.
- Expired entries are kept as a fallback. After a provider rate limit they are served with `stale: true`; see below.
- The cache is **in-process and per-worker**. With several uvicorn workers, each one has its own cache, so hit rates drop and quota usage rises. A shared cache (e.g. Redis) would be needed to scale out. Render runs a single process.

```
t=0s     GET JFK:departures  → miss → AviationStack → cached=false, expires_at=t+300
t=301s   GET JFK:departures  → miss → AviationStack → cached=false, expires_at=t+601
         (other viewers in between get cached=true with the same expires_at)
```

Weather reports are cached for 600 s and live positions for 60 s, each in its own `TTLCache`.

### Error handling and the rate-limit state

Providers never leak raw upstream details. They raise one of two exceptions, `app/errors.py` maps them to a fixed message, and what the provider really said goes to the log with keys redacted.

| Situation | API returns | Frontend shows |
|-----------|-------------|----------------|
| Upstream HTTP 429, or error code `usage_limit_reached` / `rate_limit_reached` | `200` with `stale: true` when an expired result is cached, else `429` + `Retry-After`. Either way a cooldown starts (`PROVIDER_COOLDOWN_SECONDS`, 900): no provider calls until it ends | "Showing last known data", or the "quota reached" state with polling stopped |
| This client over its allowance (60 requests/min, 30 provider calls/hour by default) | `429` + `Retry-After`, body `code: "client_rate_limited"` | "Quota reached" state |
| Network error, non-200, non-JSON, missing `data`, other API error | `502` | Generic error with retry (up to 3 automatic retries) |
| Airport code not in the table | `404`, body `code: "unknown_airport"`, no provider call | Error message |
| Malformed airport code / flight number | `422` (FastAPI validation) | Query not sent (the frontend validates with the same patterns first) |

A 429 is never retried. Retrying an exhausted quota only wastes requests, so `lib/polling.ts` turns off both `retry` and `refetchInterval` after one:

```mermaid
stateDiagram-v2
    [*] --> Idle: no valid input
    Idle --> Loading: valid IATA code / flight number
    Loading --> Showing: 200
    Showing --> Showing: refetch just after expires_at
    Showing --> Stale: 200 with stale=true
    Stale --> Showing: refetch after the cooldown
    Loading --> Error: 502 / network
    Error --> Loading: auto-retry (≤3) or Refresh
    Loading --> QuotaReached: 429
    QuotaReached --> Loading: manual Refresh only
    note right of QuotaReached: no retries, no polling
```

If you change these hooks or their error handling, keep this distinction intact.

### Frontend: where state lives

```mermaid
flowchart TB
    subgraph URL["URL query string (shareable, back/forward)"]
        P1["mode · airport · type · flight<br/>airline · status · destination · selected"]
    end

    subgraph Server["Server state — TanStack Query"]
        H1[useFlights] --> API[lib/api.ts]
        H2[useFlightLookup] --> API
        H3[useWeather] --> API
        H4[usePosition] --> API
        POLL["lib/polling.ts<br/>refetch at expires_at, no retry on 429"] -.-> H1 & H2
    end

    subgraph Local["Local / persisted state"]
        F[useFavorites] --> LS[(localStorage)]
        SF[useSavedFlights] --> LS
        RA[useRecentAirports] --> LS
        T[useTheme] --> LS
        N[useNearestAirport] --> G[lib/geo.ts + data/airports.ts]
    end

    Page["pages/Flights.tsx"]
    P1 <--> Page
    Page --> H1 & H2
    Page --> FL["lib/flightFilters.ts<br/>(pure filter functions)"]
    Page --> F & RA & N
    Page --> Board["AirportFlightsView · FlightLookupView<br/>FlightDrawer → FlightCockpit"]
    Board --> H3 & H4 & SF
```

| Kind of state | Owner | Why |
|---------------|-------|-----|
| Flight data | TanStack Query (`hooks/useFlights.ts`, `hooks/useFlightLookup.ts`), scheduled by `lib/polling.ts` | Caching, polling, retries and loading states for free |
| Weather, live position | `hooks/useWeather.ts`, `hooks/usePosition.ts` | Position is polled only while the flight is airborne, which keeps the site inside adsb.lol's daily allowance |
| Search filters | URL query params, read with `useSearchParams` in `pages/Flights.tsx` | Shareable links; back/forward undoes one filter change at a time. Typing uses `replace` so keystrokes don't flood history; dropdowns and buttons use `push`. |
| Filtering logic | `lib/flightFilters.ts` | Pure functions, separate from fetching, easy to unit test |
| Favorites, saved flights, recent airports | `hooks/useFavorites.ts`, `hooks/useSavedFlights.ts`, `hooks/useRecentAirports.ts` → localStorage (`lfw:favorites`, `lfw:saved-flights`, `lfw:recent-airports`) | Per-device, no accounts needed |
| Theme | `hooks/useTheme.ts` → localStorage (`theme`) | Light/dark preference |
| Nearest airport | `hooks/useNearestAirport.ts` + `lib/geo.ts` against the curated list in `data/airports.ts` | Runs once on first load if no airport is in the URL, or on "Use my location" |

**Example shareable URLs**

| URL | Shows |
|-----|-------|
| `/?airport=LHR` | Heathrow departures |
| `/?airport=LHR&type=arrivals&status=delayed` | Delayed arrivals into Heathrow |
| `/?airport=JFK&airline=Delta%20Air%20Lines&destination=los` | Delta departures from JFK to destinations matching "los" |
| `/?mode=flight&flight=AA100` | Flight-number lookup for AA100 |

Pages: `/` and `/flights` (Flights), `/favorites`, `/about`, `/contact`.

## Decision log

Each line is a choice that shaped the backend, what drove it, and what it costs. The ticket numbers (LFW-n) match the GitHub issues.

| Area | Decision | Why | Trade-off |
|------|----------|-----|-----------|
| Data source (LFW-1) | AviationStack by default, behind a `FlightProvider` interface, with an AeroDataBox adapter selectable through `FLIGHT_PROVIDER` | AviationStack's free plan needs no card and covers boards and lookups. The interface keeps the rest of the app provider-agnostic | 100 calls a month is used up by a public demo within days. [ADR 0001](docs/decisions/0001-data-source-strategy.md) proposes AeroDataBox Pro ($8/month, 2,500 calls); not yet adopted |
| Caching (LFW-8, LFW-2) | One in-process TTL cache, 300 s, bounded to 256 entries with LRU eviction; concurrent misses on a key share one provider call | The quota, not CPU, is the scarce resource: the cache turns "calls per viewer" into "calls per board per TTL". The bound keeps memory flat however many codes are searched | Data can be up to 5 minutes old. Per process, so more workers mean more calls |
| Stale fallback (LFW-3) | After a provider rate limit, stop calling it for 15 minutes and serve expired results marked `stale: true` | Before this, each new visitor triggered another failed call, and the expired data that would have been better than an error page was thrown away | Users can see data well past its TTL, so the UI labels it "Showing last known data" |
| Polling (LFW-12) | The API returns `expires_at`; the frontend refetches just after it | A fixed 45 s poll against a 300 s cache got the same data six times in seven | Relies on the client clock; bounded to 15 s–30 min so a skewed clock can't loop or go silent |
| Abuse protection (LFW-5) | Reject codes not in the 8,255-airport table with a 404, and limit each client to 60 requests/min and 30 provider calls/hour | A loop over made-up codes could drain the monthly quota in seconds | A shared NAT (an office, a campus) shares one allowance |
| Pagination (LFW-9) | Fetch only the first page and say when it is partial (`truncated: true`) | A busy hub has thousands of rows. Paging through ATL's 4,881 would cost about 49 calls for one search, half the free plan's month | The board shows the first 100 listings, and the notice says so |
| Times (LFW-10) | The API sends UTC instants plus the airport's zone; the frontend formats in that zone | AviationStack labels local times as UTC, so passing them through showed every board off by its airport's offset | A leg with no usable zone has its times dropped rather than shown wrong |
| Errors (LFW-7) | One shared HTTP client; fixed client-facing messages; upstream detail only in the log, keys redacted | AviationStack's key travels in the query string, so any echoed URL or exception text could leak it | Clients get less detail; operators read the log |

## Measured behaviour

**Load test (LFW-13).** `backend/loadtest/run_load_test.py` runs the real backend under one uvicorn process. Only the call to AviationStack is replaced: an in-process mock answers with a 100-flight page. Locust then drives `GET /api/flights` (method and how to run it under [Testing and CI](#testing-and-ci)). Measured 2026-11-29 on a 16-thread AMD desktop (Windows 11, Python 3.14), with no failed requests:

| Path | Users | Requests/s | p50 | p95 |
|---|---:|---:|---:|---:|
| Cache hit | 1 | 757 | 1 ms | 1 ms |
| Cache miss, upstream instant | 1 | 213 | 4 ms | 6 ms |
| Cache miss, upstream 200 ms | 1 | 5 | 220 ms | 220 ms |
| Cache hit | 50 | **1,139** | 43 ms | 47 ms |
| Cache miss, upstream instant | 50 | **222** | 210 ms | 280 ms |
| Cache miss, upstream 200 ms | 50 | 126 | 400 ms | 460 ms |

How to read the load test:

- **Throughput:** one process serves about 1,100 cached boards a second, about 5× the rate of misses.
- **Cost of a miss:** about 4 ms of CPU, spent parsing 100 rows, placing each time in its airport's zone, and building the response.
- **Latency:** the 50-user rows are queueing at saturation; the 1-user rows show what a single request costs.
- **The 200 ms scenario:** it carries about 20 ms beyond the mock's delay, which is likely Windows' ~15 ms timer resolution.
- **On Render:** the free plan gives the process a fraction of one CPU, so expect less there.

**Counters (LFW-6).** `GET /metrics` reports requests, 429s and 5xx, flight cache hits, misses and stale answers, upstream calls and their latency, and provider rate limits. The load-test runner reads these after every scenario, and refuses to print numbers when they disagree with what the scenario claims to measure. In the 50-user run they showed:

- **Cache-hit scenario:** 33,535 hits, 1 miss and 1 upstream call. One provider call served every request.
- **Each cache-miss scenario:** 0 hits, with exactly one upstream call per miss.

**What that means for the quota.** An open board costs at most `3600 / CACHE_TTL_SECONDS` provider calls an hour (12 at the default), whatever the number of viewers. The board polls once per expiry instead of about 7 times, and after a rate limit there are no provider calls for the 15-minute cooldown.

## API reference

### `GET /api/flights`

| Param | Required | Format | Default |
|-------|----------|--------|---------|
| `airport` | yes | 3-letter IATA code (case-insensitive) that is in the airport table | — |
| `type` | no | `departures` \| `arrivals` | `departures` |

```bash
curl "http://localhost:8000/api/flights?airport=jfk&type=departures"
```

```json
{
  "airport": "JFK",
  "type": "departures",
  "fetched_at": "2026-11-29T18:04:12.511Z",
  "cached": false,
  "expires_at": "2026-11-29T18:09:12.511Z",
  "stale": false,
  "truncated": true,
  "total_available": 1342,
  "flights": [
    {
      "flight_number": "BA112",
      "airline": "British Airways",
      "origin": { "iata": "JFK", "name": "John F Kennedy International" },
      "destination": { "iata": "LHR", "name": "Heathrow" },
      "scheduled_time": "2026-11-29T23:30:00Z",
      "estimated_time": "2026-11-29T23:52:00Z",
      "actual_time": null,
      "status": "delayed",
      "terminal": "7",
      "gate": "B24",
      "timezone": "America/New_York",
      "callsign": "BAW112"
    }
  ]
}
```

- `fetched_at`: when the data was fetched from the provider, also on cache hits.
- `expires_at`: when asking again can first return newer data.
- `stale`: expired data, served because the provider is refusing calls.
- `truncated` / `total_available`: the provider had more than its first page.

### `GET /api/flights/lookup`

| Param | Required | Format |
|-------|----------|--------|
| `flight_number` | yes | 2–3 letter airline code + 1–4 digits + optional letter, e.g. `AA100`, `DL2042` |

```bash
curl "http://localhost:8000/api/flights/lookup?flight_number=AA100"
```

Returns `{ "flight_number", "fetched_at", "cached", "expires_at", "stale", "flights": [...] }`. `flights` can contain several entries (e.g. the same flight number on different days or legs).

`flight.status` is one of `scheduled`, `active`, `landed`, `cancelled`, `diverted`, `delayed`, `unknown`.

### Other routes

- `GET /api/weather?airport={IATA}`: the airport's latest METAR, decoded (cached 10 minutes). `404` when the airport has no station or no current report.
- `GET /api/position?callsign={ICAO callsign}`: the aircraft's latest ADS-B position from adsb.lol, or `aircraft: null` when nothing is transmitting it (cached 60 s).
- `GET /api/airports?codes=JFK,LHR`: names and coordinates for 1–10 airports.
- `GET /healthz`: `{"status": "ok"}`, with no upstream call. Render's health check.
- `GET /metrics`: the counters described under [Measured behaviour](#measured-behaviour).

`/healthz` and `/metrics` are outside `/api`, so the per-client limits never apply to them.

**Errors:**

- `404`: unknown airport (`code: "unknown_airport"`).
- `422`: invalid parameters.
- `429`: the provider's quota or rate limit, or this client's own allowance (`code: "client_rate_limited"`). Both send a `Retry-After` header when the wait is known.
- `502`: any other upstream failure.

Bodies look like `{ "detail": "..." }`, with a fixed message per status. Nothing from the provider's own response is passed on.

### Times and time zones

Each flight's `scheduled_time`, `estimated_time` and `actual_time` are instants in UTC, never airport wall-clock values. The flight's `timezone` field says which zone to show them in:

- **Which airport's zone:** the airport the times belong to. That's the origin on a departures board and on a flight-number lookup, and the destination on an arrivals board.
- **Format:** an IANA name such as `America/New_York`, or a fixed offset such as `-05:00` when the provider gives only an offset. It is `null` when the provider does not say.

The frontend formats every time in that zone and labels it (`11:50 PM EST`), so a viewer in Tokyo and a viewer in Atlanta see the same board. With no `timezone` it falls back to the viewer's own zone, still labelled. See [Provider time formats](backend/README.md#provider-time-formats) for how each provider's times are read.

## Flight-data provider

The backend can read from either of two providers. These environment variables choose one:

| Variable | Default | Purpose |
|---|---|---|
| `FLIGHT_PROVIDER` | `aviationstack` | Which provider to call: `aviationstack` or `aerodatabox`. |
| `AVIATIONSTACK_API_KEY` | none | Required when the provider is `aviationstack`. |
| `AERODATABOX_API_KEY` | none | Required when the provider is `aerodatabox`. AeroDataBox is reached through RapidAPI, so this is a RapidAPI key from a plan at [rapid.aerodatabox.com/pricing](https://rapid.aerodatabox.com/pricing). |
| `AERODATABOX_BASE_URL` | `https://aerodatabox.p.rapidapi.com` | The RapidAPI gateway. Leave it alone unless RapidAPI gives you a different host. |

Only the selected provider's key has to be set, and the backend refuses to start without it. Every other setting (cache, limits, cooldown, log level) is listed with its default in `backend/.env.example`.

AviationStack's free plan allows 100 calls a month, which a public demo uses up within days. AeroDataBox allows 200 board calls a month for free and 2,500 for $8. [docs/decisions/0001-data-source-strategy.md](docs/decisions/0001-data-source-strategy.md) has the comparison, the traffic arithmetic and the steps to switch.

The AeroDataBox adapter was written from the provider's published API description and is tested against mocked responses only. It has not yet been run against the live API, so check a board and a flight lookup by hand after switching.

## Project structure

```
backend/
  app/
    main.py            app factory: lifespan, middleware, routers
    config.py          Settings from env / .env
    errors.py          exceptions → status codes, fixed messages, redacted logs
    routers/           flights, weather, position, health (/healthz, /metrics); shared rate-limit dependency
    services/          FlightService (cache, cooldown, stale fallback), weather and position services
    providers/         FlightProvider interface, AviationStack and AeroDataBox adapters, METAR and adsb.lol clients
    models/            Pydantic response schemas
    core/              TTL cache, rate limiter, shared HTTP client, key redaction, logging and metrics, airport table
    data/airports.json IATA → ICAO, name and position, from OurAirports
  scripts/             build_airport_codes.py, which regenerates data/airports.json
  tests/               pytest suites
  loadtest/            Locust load test against the app with a mocked provider
  Dockerfile           used by Render
frontend/
  src/
    pages/             Flights (home), Favorites, About, Contact
    components/        split-flap board, cockpit drawer, live map, search form, header
    hooks/             useFlights, useFlightLookup, useWeather, usePosition, useFavorites, useSavedFlights, …
    lib/               API client, polling rules, flight filters, time and status formatting, geo helpers
    data/airports.ts   curated airport list (coords + city) for geolocation and city search
    types/flight.ts    TS mirror of the backend models
  e2e/                 Playwright smoke test, with its mocked API and fixtures
docs/decisions/        architecture decision records
render.yaml            Render Blueprint for the backend
.github/               CI workflow and Dependabot
```

## Testing and CI

```bash
cd backend && pytest --cov             # tests with coverage, fails under 90%
cd backend && ruff check . && mypy     # lint and type check
cd frontend && npm run test            # or `npm run test:watch`
cd frontend && npm run test:coverage   # tests with coverage, fails under the thresholds in vitest.config.ts
cd frontend && npm run lint && npm run build
```

CI (`.github/workflows/ci.yml`) runs all of these, plus the end-to-end smoke test, on every PR and every push to `main`. Dependabot opens weekly dependency update PRs.

Notes:
- `backend/conftest.py` sets a dummy `AVIATIONSTACK_API_KEY` before anything imports `app.config`, and lifts the per-client limits for the app the test modules share. New backend tests that import the app depend on it.
- `vitest.config.ts` is separate from `vite.config.ts` so the production `tsc -b` never type-checks test-only config.

### End-to-end smoke test

```bash
cd frontend
npx playwright install chromium   # once, to download the browser
npm run test:e2e
```

Playwright builds the frontend, serves it with `vite preview` and drives it in headless Chromium:

- **What it covers:** searching an airport, filtering, saving a favorite, a rate-limited API, a flight-number lookup and a live position.
- **No backend needed:** the API is mocked in the browser from `frontend/e2e/fixtures/flights.ts`, so it needs no `.env` file and no API key.
- **After a failure:** `npx playwright show-report` opens the report with a trace of each failed test. CI uploads the same report as an artifact.

### Load test

```bash
cd backend
pip install -r requirements-dev.txt -r loadtest/requirements.txt
python loadtest/run_load_test.py            # 50 users, 30 s per scenario
python loadtest/run_load_test.py --users 1  # unloaded latency
```

The runner starts `loadtest/mock_app.py` (the real app with only the AviationStack call answered in process) under one uvicorn process. It then runs three Locust scenarios from `loadtest/locustfile.py`:

- **Cache hit:** one board, already cached.
- **Cache miss, upstream instant:** cache TTL 0, a different airport and direction every request, and the mock answering at once.
- **Cache miss, upstream 200 ms:** the same, with the mock taking 200 ms.

It checks the app's `/metrics` after each scenario, then prints the Markdown table shown under [Measured behaviour](#measured-behaviour). It spends no quota and makes no network call.

## Deployment

Deploy the backend first, since the frontend needs its live URL. Recommended: Render (backend) + Vercel (frontend), both free tier.

```mermaid
flowchart LR
    A["1 · Deploy backend on Render<br/>(placeholder CORS_ORIGINS)"] --> B["2 · Deploy frontend on Vercel<br/>VITE_API_URL = Render URL"]
    B --> C["3 · Set CORS_ORIGINS on Render<br/>= Vercel URL, redeploy"]
```

### Backend (Render)

1. On [render.com](https://render.com), **New > Blueprint**, connect this GitHub repo. Render reads `render.yaml` at the repo root and configures the service automatically, including `/healthz` as its health check and `TRUSTED_PROXY_HOPS=1` so each visitor gets their own rate-limit allowance behind Render's proxy.
2. When prompted for env vars, set:
   - `AVIATIONSTACK_API_KEY`: your key from [aviationstack.com](https://aviationstack.com/).
   - `AERODATABOX_API_KEY`: only used when `FLIGHT_PROVIDER` is `aerodatabox` (see [Flight-data provider](#flight-data-provider)). `render.yaml` sets `FLIGHT_PROVIDER` to `aviationstack`, so any placeholder will do until you switch.
   - `CORS_ORIGINS`: a placeholder for now (e.g. `http://localhost:5173`). You'll update it once the frontend URL exists.
3. Deploy, then copy the resulting service URL (e.g. `https://liveflightwatch-backend.onrender.com`).
4. Render's free tier spins the service down after ~15 minutes idle. The first request after that takes 30–60 s to cold-start, and the in-memory cache and counters start empty.

Without a Blueprint, create the service manually as a **Web Service** with runtime "Docker", root directory `backend`, health check path `/healthz`, and the same env vars.

### Frontend (Vercel)

1. On [vercel.com](https://vercel.com), **New Project**, import this repo.
2. Set **Root Directory** to `frontend` (this is a monorepo).
3. The framework preset should auto-detect as Vite (`npm run build`, output `dist/`).
4. Add environment variable `VITE_API_URL` = the Render backend URL.
5. Deploy, then copy the frontend URL (e.g. `https://liveflightwatch.vercel.app`).
6. Back on Render, set `CORS_ORIGINS` to that frontend URL and redeploy the backend.

`frontend/vercel.json` rewrites all paths to `index.html` so client-side routes like `/favorites` work on refresh. See `backend/.env.example` and `frontend/.env.example` for every local default.

## Extending the project

**Swap or add a data provider.** Write a class that implements `FlightProvider`:

- `get_flights` returns a `FlightPage`. Set `truncated` if the provider pages and there is more.
- `get_flight_by_number` returns a `list[Flight]`.
- Both raise `RateLimitError` or `ProviderError` on failure. Put upstream text in those messages only after passing it through a `SecretRedactor`.

Then add it to `build_provider` in `providers/factory.py` and to `FlightProviderName` in `config.py`. The service, routers and frontend need no changes.

```python
class MyProvider(FlightProvider):
    async def get_flights(self, airport: str, flight_type: FlightType) -> FlightPage:
        ...  # call upstream through the shared client, map to Flight, raise RateLimitError / ProviderError

    async def get_flight_by_number(self, flight_number: str) -> list[Flight]:
        ...
```

**Add a field to `Flight`.** Update `backend/app/models/flight.py`, map it in each provider's `_to_flight`, mirror it in `frontend/src/types/flight.ts`, then render it on the board or in the cockpit.

**Add a filter.** Add a pure function to `lib/flightFilters.ts` (with a test), a query param plus setter in `pages/Flights.tsx`, and, if it should be saveable, a field on `Favorite` in `hooks/useFavorites.ts`.

## License

MIT — see [LICENSE](LICENSE).
