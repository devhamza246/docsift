from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://docsift:docsift@127.0.0.1:25432/docsift"
    test_database_url: str = "postgresql+psycopg://docsift:docsift@127.0.0.1:25432/docsift_test"
    redis_url: str = "redis://127.0.0.1:26379/0"
    s3_endpoint: str = "http://127.0.0.1:29000"
    s3_bucket: str = "docsift"
    s3_access_key: str = "docsift"
    s3_secret_key: str = "docsift-secret"
    anthropic_api_key: str = ""
    review_threshold: float = 0.8
    daily_spend_cap_usd: float = 2.0
    rate_limit_per_min: int = 20
    max_upload_mb: int = 5
    max_pages: int = 5
    max_text_chars: int = 60_000  # per document; five dense pages are about 25,000
    max_uploads_per_day: int = 30  # new documents per address in 24 h; duplicates and rejected files are free
    max_pending_runs: int = 12
    trust_proxy_headers: bool = False
    haiku_model: str = "claude-haiku-5-5"
    sonnet_model: str = "claude-sonnet-5-5"
    demo_reset_interval_h: int = 6
    corrections_archive_path: str = ""  # reset appends deleted documents' corrections here when set
    retention_minutes: int = 30  # finished documents are purged this long after they finish; 0 keeps them until the reset
    stale_after_min: int = 30  # the sweeper fails queued/processing documents older than this


@lru_cache
def get_settings() -> Settings:
    return Settings()
