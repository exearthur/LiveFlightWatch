from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.cache import DEFAULT_MAX_ENTRIES

FlightProviderName = Literal["aviationstack", "aerodatabox"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Which upstream flight-data provider to call. Only the selected
    # provider's API key has to be set.
    flight_provider: FlightProviderName = "aviationstack"
    aviationstack_api_key: str = ""
    aviationstack_base_url: str = "https://api.aviationstack.com/v1/flights"
    aerodatabox_api_key: str = ""
    aerodatabox_base_url: str = "https://aerodatabox.p.rapidapi.com"
    cache_ttl_seconds: int = 300
    # After the provider reports its rate limit or quota, how long (seconds)
    # the app makes no further calls to it. Meanwhile expired results are
    # served as stale, and searches with nothing cached get a 429.
    provider_cooldown_seconds: int = Field(default=900, ge=1)
    cache_max_entries: int = Field(default=DEFAULT_MAX_ENTRIES, ge=1)
    cors_origins: str = "http://localhost:5173"
    # Level of the app's own JSON logs (request and upstream-call lines are INFO).
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Airport weather (METAR) from aviationweather.gov: free, with no key.
    # Airports report about hourly, so ten minutes of caching loses little.
    aviationweather_base_url: str = "https://aviationweather.gov/api/data"
    weather_cache_ttl_seconds: int = Field(default=600, ge=1)
    # Live aircraft positions from adsb.lol: free, with no key, but a few
    # hundred requests a day for the whole app, so viewers share lookups.
    adsblol_base_url: str = "https://api.adsb.lol/v2"
    position_cache_ttl_seconds: int = Field(default=60, ge=1)

    # Per-client rate limits on the /api routes. Every request counts towards
    # the first; only requests that make the app call the provider (a cache
    # miss that starts a fetch) count towards the second, much lower one.
    rate_limit_requests: int = Field(default=60, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    rate_limit_upstream_calls: int = Field(default=30, ge=1)
    rate_limit_upstream_window_seconds: int = Field(default=3600, ge=1)
    # Most clients either limiter keeps counts for at once.
    rate_limit_max_clients: int = Field(default=10_000, ge=1)
    # How many reverse proxies in front of the app append to X-Forwarded-For.
    # 0 ignores the header and uses the connection's own address, which is the
    # only safe value when clients can reach the app directly.
    trusted_proxy_hops: int = Field(default=0, ge=0)

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_case_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_api_key_for_selected_provider(self) -> Self:
        api_key = (
            self.aerodatabox_api_key
            if self.flight_provider == "aerodatabox"
            else self.aviationstack_api_key
        )
        if not api_key.strip():
            raise ValueError(
                f"{self.flight_provider.upper()}_API_KEY must be set "
                f"when FLIGHT_PROVIDER={self.flight_provider}"
            )
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
