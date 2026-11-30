import os

# Ensure Settings() can be constructed without a real .env file or a real
# AviationStack API key. Must run before any test module imports app.config
# (directly or transitively via app.main / app.routers.flights).
os.environ.setdefault("AVIATIONSTACK_API_KEY", "test-api-key")

# Several test modules share the module-level app from app.main, and so its
# per-client rate limiter: every TestClient request comes from the same
# client. Lift its limits out of reach so those tests never trip it. The
# limiter's own tests build apps with explicit, small limits.
os.environ.setdefault("RATE_LIMIT_REQUESTS", "1000000")
os.environ.setdefault("RATE_LIMIT_UPSTREAM_CALLS", "1000000")
