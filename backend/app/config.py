from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://docsift:docsift@127.0.0.1:15432/docsift"
    redis_url: str = "redis://127.0.0.1:16379/0"
    s3_endpoint: str = "http://127.0.0.1:19000"
    s3_bucket: str = "docsift"
    s3_access_key: str = "docsift"
    s3_secret_key: str = "docsift-secret"
    anthropic_api_key: str = ""
    review_threshold: float = 0.8
    daily_spend_cap_usd: float = 2.0
    rate_limit_per_min: int = 20
    max_upload_mb: int = 5
    max_pages: int = 5
    trust_proxy_headers: bool = False
    haiku_model: str = "claude-haiku-4-5"
    sonnet_model: str = "claude-sonnet-4-5"
    demo_reset_interval_h: int = 6


@lru_cache
def get_settings() -> Settings:
    return Settings()
