# LiveFlightWatch

A universal flight tracker — live departures and arrivals for any airport worldwide, plus lookup by flight number. No waiting on the slow board at the gate.

**Live:** [live-flight-watch.vercel.app](https://live-flight-watch.vercel.app)

## Features

- Live departures/arrivals for any airport by IATA code (e.g. `JFK`, `LHR`)
- Flight number lookup (e.g. `AA100`) as an alternative search mode
- Filter results by airline and status
- Favorites — save a search and jump back to it from the Favorites page
- Recently-searched airports for quick re-access
- Light/dark mode
- Desktop table + mobile card layout
- Times shown in the airport's own local time with a zone label (e.g. `10:45 PM EST`), whichever time zone you are viewing from, with the date added when a time is not on today's date at the airport
- Searches are shareable via URL (filters sync to query params) and support browser back/forward
- Graceful handling of the flight-data provider's rate limit (a "quota reached" state instead of a generic error, with polling paused until it clears)

## Tech stack

**Backend** (`backend/`): Python, FastAPI, httpx (async), Pydantic — a thin proxy over a flight-data API with an in-memory TTL cache and a provider-adapter layer. Two providers are implemented, [AviationStack](https://aviationstack.com/) (the default) and [AeroDataBox](https://aerodatabox.com/), and a setting picks between them (see [Flight-data provider](#flight-data-provider)).

**Frontend** (`frontend/`): React 19, TypeScript, Vite, Tailwind CSS v4, TanStack Query, React Router.

**Testing**: pytest (backend), Vitest + React Testing Library (frontend), both with coverage, plus a Playwright end-to-end smoke test of the frontend against a mocked API.

**CI**: GitHub Actions runs ruff, mypy and pytest on the backend, lint, tests and build on the frontend, and the end-to-end smoke test in Chromium, on every push to `main` and every PR (`.github/workflows/ci.yml`). Both test suites report coverage and fail below a minimum threshold. Dependabot opens weekly dependency update PRs (`.github/dependabot.yml`).

## Project structure

```
backend/
  app/
    routers/       FastAPI route handlers
    services/       caching/orchestration between routers and providers
    providers/      FlightProvider interface + the AviationStack and AeroDataBox implementations
    models/         Pydantic response schemas
    core/           TTL cache
  tests/
  loadtest/         Locust load test against the app with a mocked provider
frontend/
  src/
    pages/          Flights (home), Favorites, About, Contact
    components/     FlightsTable and shared UI
    hooks/          useFlights, useFlightLookup, useFavorites, useRecentAirports, useTheme, useNearestAirport
    lib/            API client, filter/geo helpers, flight-time formatting
  e2e/              Playwright smoke test, with its mocked API and fixtures
```

## Local development

### Backend

```
cd backend
python -m venv .venv && .venv\Scripts\activate   # or `source .venv/bin/activate` on macOS/Linux
pip install -r requirements-dev.txt   # runtime deps plus pytest, ruff and mypy
cp .env.example .env   # then fill in a real AVIATIONSTACK_API_KEY from aviationstack.com
uvicorn app.main:app --reload --port 8000
```

API docs are then available at `http://localhost:8000/docs`.

Dependencies are pinned to exact versions. `requirements.txt` holds what the app needs to run and is all the Docker image installs; `requirements-dev.txt` adds the test and lint tools on top of it.

### Frontend

```
cd frontend
npm install
cp .env.example .env   # VITE_API_URL should point at the backend above (http://localhost:8000 by default)
npm run dev
```

## Testing

```
cd backend && pytest --cov             # tests with coverage, fails under 90%
cd backend && ruff check . && mypy     # lint and type check
cd frontend && npm run test            # or `npm run test:watch`
cd frontend && npm run test:coverage   # tests with coverage, fails under the thresholds in vitest.config.ts
```

Also run `npm run lint` and `npm run build` in `frontend/` before pushing — CI checks both, along with everything above.

### End-to-end smoke test

```
cd frontend
npx playwright install chromium   # once, to download the browser
npm run test:e2e
```

Playwright builds the frontend, serves it with `vite preview` and drives it in headless Chromium: searching an airport, filtering, saving a favorite, a rate-limited API and a flight-number lookup. The API is mocked in the browser from `frontend/e2e/fixtures/flights.ts`, so it needs no backend, no `.env` file and no API key. After a failure, `npx playwright show-report` opens the report with a trace of each failed test; CI uploads the same report as an artifact.

### Load test

```
cd backend
pip install -r requirements-dev.txt -r loadtest/requirements.txt
python loadtest/run_load_test.py            # 50 users, 30 s per scenario
python loadtest/run_load_test.py --users 1  # unloaded latency
```

The runner starts the real backend under one uvicorn process, as on Render. Only the call to AviationStack is replaced: an in-process mock answers it with a 100-flight page (`backend/loadtest/mock_app.py`), so the test spends no quota and makes no network call. The runner then drives `GET /api/flights` with Locust (`backend/loadtest/locustfile.py`) in three scenarios:

- **Cache hit:** one board, already cached.
- **Cache miss:** a cache TTL of 0 and a different airport and direction on every request, so each request is parsed from the mocked upstream response. This runs once with the mock answering at once (the app's own cost) and once with it taking 200 ms.

After each scenario the runner checks the app's `/metrics` counters (LFW-6). If the hits and misses aren't what the scenario says, it fails rather than reporting numbers that measured something else.

**Results**, measured 2026-11-29 on a 16-thread AMD desktop (Windows 11, Python 3.14), every request answered without error:

| Path | Users | Requests/s | p50 | p95 |
|---|---:|---:|---:|---:|
| Cache hit | 1 | 757 | 1 ms | 1 ms |
| Cache miss, upstream instant | 1 | 213 | 4 ms | 6 ms |
| Cache miss, upstream 200 ms | 1 | 5 | 220 ms | 220 ms |
| Cache hit | 50 | **1,139** | 43 ms | 47 ms |
| Cache miss, upstream instant | 50 | **222** | 210 ms | 280 ms |
| Cache miss, upstream 200 ms | 50 | 126 | 400 ms | 460 ms |

How to read these numbers:

- **Throughput:** one process serves about 1,100 cached boards a second, about 5× the rate of misses. A miss costs about 4 ms of CPU: parsing 100 rows, placing each time in its airport's zone, and building the response.
- **The 50-user latencies** are what each request waited at that saturation point, mostly queueing behind the others.
- **The 1-user rows** show the cost of a request on an idle server.
- **The 200 ms scenario** carries about 20 ms beyond the mock's delay, more than the 4 ms a miss costs. Windows' ~15 ms timer resolution is the likely cause.
- **On Render:** the free plan gives the process a fraction of one CPU, so expect less there. Rerun the script on the target machine before quoting numbers for it.

## API reference

- `GET /api/flights?airport={IATA}&type=departures|arrivals` — flights for an airport (defaults to `departures`).
- `GET /api/flights/lookup?flight_number={code}` — a specific flight (e.g. `AA100`).

Both return `429` if the upstream provider's rate limit is hit, and `502` on other upstream failures. The body is `{"detail": "<message>"}`, and the message is fixed for each status:

- `429`: `The flight-data provider's request limit has been reached. Please try again later.`
- `502`: `The flight-data provider is unavailable right now. Please try again in a few minutes.`

Nothing from the provider's own response is passed on to the client. The provider's status code, error code and message are written to the backend log instead, with the API key redacted.

### Times and time zones

Each flight's `scheduled_time`, `estimated_time` and `actual_time` are instants in UTC (e.g. `2026-11-13T04:50:00Z`), never airport wall-clock values. The flight's `timezone` field says which zone to show them in: the zone of the airport the times belong to. That is the origin on a departures board and on a flight-number lookup, and the destination on an arrivals board. It is an IANA name such as `America/New_York`, or a fixed offset such as `-05:00` when the provider gives only an offset, or `null` when the provider does not say.

The frontend formats every time in that zone and labels it (`11:50 PM EST`), so a viewer in Tokyo and a viewer in Atlanta see the same board. With no `timezone` it falls back to the viewer's own zone, still labelled. The clock style (12 or 24 hour) and the zone abbreviations follow the viewer's browser locale.

AviationStack does not send real UTC: see [Provider time formats](backend/README.md#provider-time-formats) for how each provider's times are read.

## Flight-data provider

The backend can read from either of two providers. These environment variables choose one:

| Variable | Default | Purpose |
|---|---|---|
| `FLIGHT_PROVIDER` | `aviationstack` | Which provider to call: `aviationstack` or `aerodatabox`. |
| `AVIATIONSTACK_API_KEY` | none | Required when the provider is `aviationstack`. |
| `AERODATABOX_API_KEY` | none | Required when the provider is `aerodatabox`. AeroDataBox is reached through RapidAPI, so this is a RapidAPI key from a plan at [rapid.aerodatabox.com/pricing](https://rapid.aerodatabox.com/pricing). |
| `AERODATABOX_BASE_URL` | `https://aerodatabox.p.rapidapi.com` | The RapidAPI gateway. Leave it alone unless RapidAPI gives you a different host. |

Only the selected provider's key has to be set, and the backend refuses to start without it.

AviationStack's free plan allows 100 calls a month, which a public demo uses up within days. AeroDataBox allows 200 board calls a month for free and 2,500 for $8. [docs/decisions/0001-data-source-strategy.md](docs/decisions/0001-data-source-strategy.md) has the comparison, the traffic arithmetic and the steps to switch.

The AeroDataBox adapter was written from the provider's published API description and is tested against mocked responses only. It has not yet been run against the live API, so check a board and a flight lookup by hand after switching.

## Deployment

Deploy the backend first, since the frontend needs its live URL. Recommended: Render (backend) + Vercel (frontend), both free-tier.

### Backend (Render)

1. On [render.com](https://render.com), **New > Blueprint**, connect this GitHub repo. Render will read `render.yaml` at the repo root and configure the service automatically.
2. When prompted for env vars, set:
   - `AVIATIONSTACK_API_KEY` — your key from [aviationstack.com](https://aviationstack.com/).
   - `AERODATABOX_API_KEY` — only used when `FLIGHT_PROVIDER` is `aerodatabox` (see [Flight-data provider](#flight-data-provider)). `render.yaml` sets `FLIGHT_PROVIDER` to `aviationstack`, so any placeholder will do until you switch.
   - `CORS_ORIGINS` — leave a placeholder for now (e.g. `http://localhost:5173`); you'll update it once the frontend URL exists (step 3 below).
3. Deploy, then copy the resulting service URL (e.g. `https://liveflightwatch-backend.onrender.com`).
4. Note: Render's free tier spins the service down after ~15 minutes idle; the first request after that takes 30-60s to cold-start.

Without a Blueprint, the same service can be created manually as a **Web Service** with runtime "Docker", root directory `backend`, and the same env vars above.

### Frontend (Vercel)

1. On [vercel.com](https://vercel.com), **New Project**, import this repo.
2. Set **Root Directory** to `frontend` (this is a monorepo — Vercel needs to know the frontend isn't at the repo root).
3. Framework preset should auto-detect as Vite (`npm run build`, output `dist/`).
4. Add environment variable `VITE_API_URL` = the Render backend URL from step 3 above.
5. Deploy, then copy the resulting frontend URL (e.g. `https://liveflightwatch.vercel.app`).
6. Go back to the Render service's env vars and update `CORS_ORIGINS` to this real frontend URL, then redeploy the backend so it accepts requests from it.

See `backend/.env.example` and `frontend/.env.example` for the full list of local defaults.
