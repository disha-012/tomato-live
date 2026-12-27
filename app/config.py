from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DATABASE_URL: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    REDIS_URL: str = "redis://localhost:6379/0"
    SECRET_KEY: str = "change-me-at-least-32-chars-long-000"
    PAYMENT_WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    ENABLE_EVAL: bool = False
    RUN_WORKER: bool = True
    ADMIN_SECRET: str = ""
    DEMO_LOGINS: bool = False
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-4o-mini"
    ENVIRONMENT: str = "development"
    OFFER_TTL_SECONDS: int = 30
    DISPATCH_RADIUS_KM: float = 5.0
    RIDER_OFFLINE_SECONDS: int = 60
    RIDER_AVG_SPEED_MS: float = 8.3
    PING_RATE_LIMIT: int = 10
    ORDER_RATE_LIMIT: int = 600

    @field_validator("DATABASE_URL")
    @classmethod
    def async_url(cls, v: str) -> str:
        parts = urlsplit(v.strip())
        query = dict(parse_qsl(parts.query))
        mode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        if mode:
            query["ssl"] = mode
        return urlunsplit(("postgresql+asyncpg", parts.netloc, parts.path, urlencode(query), ""))


settings = Settings()
if settings.ENVIRONMENT != "development" and (
    settings.SECRET_KEY.startswith("change-me") or len(settings.SECRET_KEY) < 32
):
    raise RuntimeError("Set SECRET_KEY to 32+ random characters")
