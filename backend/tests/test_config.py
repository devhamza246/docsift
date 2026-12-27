from pathlib import Path

from app.llm.pricing import unpriced_models
from app.config import Settings, get_settings

SECRETS = {"s3_access_key", "s3_secret_key", "anthropic_api_key"}
ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


def _env_keys() -> set[str]:
    keys = set()
    for line in ENV_EXAMPLE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keys.add(line.split("=", 1)[0].lower())
    return keys


def test_env_example_matches_settings():
    fields = set(Settings.model_fields)
    keys = _env_keys()
    assert keys <= fields
    assert (fields - SECRETS) <= keys


def test_defaults():
    s = get_settings()
    assert s.review_threshold == 0.8
    assert s.max_upload_mb == 5
    assert s.max_pages == 5
    assert s.trust_proxy_headers is False


def test_model_and_port_defaults():
    s = get_settings()
    assert s.haiku_model == "claude-haiku-5-5"
    assert s.sonnet_model == "claude-sonnet-5-6"
    assert unpriced_models(s) == []
    assert ":25432/" in s.database_url
    assert ":26379/" in s.redis_url
    assert s.s3_endpoint.endswith(":29000")


def test_unavailable_fails_under_ci_and_skips_otherwise(monkeypatch):
    import pytest
    from _pytest.outcomes import Failed, Skipped

    from dbutil import unavailable

    monkeypatch.setenv("CI", "true")
    with pytest.raises(Failed):
        unavailable("db down")
    monkeypatch.delenv("CI")
    with pytest.raises(Skipped):
        unavailable("db down")
