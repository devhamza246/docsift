"""Static checks on the deployment files (no Docker needed)."""

import re
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app import storage
from app.api import main as api_main

ROOT = Path(__file__).resolve().parents[2]
SERVICES = {"api", "worker", "maintenance", "ui", "postgres", "redis", "minio"}


def compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def env_example_keys() -> set[str]:
    keys = set()
    for line in (ROOT / ".env.example").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            keys.add(line.split("=", 1)[0])
    return keys


def test_compose_has_expected_services_and_project_name():
    c = compose()
    assert c["name"] == "docsift"
    assert set(c["services"]) == SERVICES
    assert set(c["volumes"]) == {"pgdata", "miniodata"}


def test_compose_every_service_has_healthcheck_and_mem_limit():
    for name, svc in compose()["services"].items():
        assert svc.get("healthcheck", {}).get("test"), f"{name}: no healthcheck"
        assert svc.get("mem_limit"), f"{name}: no mem_limit"


def test_compose_every_service_restarts_and_is_on_private_network():
    for name, svc in compose()["services"].items():
        assert svc.get("restart") == "unless-stopped", name
        assert svc.get("networks") == ["docsift"], name


def test_compose_ports_are_loopback_by_default():
    services = compose()["services"]
    for name in ("api", "ui"):
        ports = services[name]["ports"]
        assert ports, name
        for p in ports:
            assert str(p).startswith("${DOCSIFT_BIND:-127.0.0.1}:"), f"{name}: {p}"
    # Only api and ui publish anything; postgres, redis and minio stay private.
    for name in ("postgres", "redis", "minio", "worker", "maintenance"):
        assert "ports" not in services[name], name
    assert services["api"]["ports"] == ["${DOCSIFT_BIND:-127.0.0.1}:${DOCSIFT_API_PORT:-8790}:8000"]
    assert services["ui"]["ports"] == ["${DOCSIFT_BIND:-127.0.0.1}:${DOCSIFT_UI_PORT:-8791}:8501"]


def test_compose_env_keys_match_env_example():
    c = compose()
    api_env = set(c["services"]["api"]["environment"])
    assert api_env == set(c["services"]["worker"]["environment"]) == set(c["services"]["maintenance"]["environment"])
    expected = env_example_keys() - {"TEST_DATABASE_URL"}  # tests only
    assert api_env == expected


def test_compose_ui_points_at_api_service():
    assert compose()["services"]["ui"]["environment"]["API_URL"] == "http://api:8000"


def test_compose_scheduled_jobs_do_not_share_the_document_worker():
    services = compose()["services"]
    worker, maint = (" ".join(services[n]["command"]) for n in ("worker", "maintenance"))
    for cmd in (worker, maint):
        assert "app.tasks.celery_app" in cmd and "--concurrency=1" in cmd
    assert " -B" not in worker and "--queues=celery" in worker
    assert " -B" in maint and "--queues=maintenance" in maint
    assert "--schedule=/tmp/celerybeat-schedule" in maint  # cwd is not writable by the unprivileged user
    for n in ("worker", "maintenance"):
        assert services[n]["depends_on"]["api"]["condition"] == "service_healthy"


def test_scheduled_jobs_are_routed_to_maintenance_and_documents_are_time_limited():
    from app import tasks

    for entry in tasks.celery_app.conf.beat_schedule.values():
        route = tasks.celery_app.amqp.router.route({}, entry["task"])
        assert route["queue"].name == "maintenance", entry["task"]
    doc = tasks.process_document_task
    assert tasks.celery_app.amqp.router.route({}, doc.name)["queue"].name == "celery"
    assert 0 < doc.soft_time_limit < doc.time_limit
    assert tasks.WORST_CASE_PROCESSING_S < tasks.get_settings().stale_after_min * 60


def test_compose_api_migrates_then_serves():
    cmd = " ".join(compose()["services"]["api"]["command"])
    assert cmd.index("alembic -c alembic.ini upgrade head") < cmd.index("uvicorn app.api.main:app")


def test_compose_minio_image_pinned_by_digest():
    assert re.fullmatch(r"bitnamilegacy/minio@sha256:[0-9a-f]{64}", compose()["services"]["minio"]["image"])


def test_compose_postgres_and_redis_images():
    s = compose()["services"]
    assert s["postgres"]["image"] == "postgres:16-alpine"
    assert s["redis"]["image"] == "redis:7-alpine"
    assert "noeviction" in s["redis"]["command"]  # Celery broker: the queue must never be evicted
    assert "allkeys-lru" not in s["redis"]["command"]


def test_deploy_script_uses_project_docsift_demo():
    text = (ROOT / "deploy.sh").read_text()
    assert "-p docsift-demo" in text
    assert "deploy.env" in text and "docker-compose.override.yml" in text
    assert "up -d --build --wait" in text
    assert (ROOT / "deploy.sh").stat().st_mode & 0o111


def test_gitignore_lists_deploy_env_and_override():
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text().splitlines()}
    assert {".env", "deploy.env", "docker-compose.override.yml"} <= lines


def test_example_files_are_committed_and_match_spec():
    env = (ROOT / "deploy.env.example").read_text()
    for line in ("DOCSIFT_API_PORT=8790", "DOCSIFT_UI_PORT=8791", "DAILY_SPEND_CAP_USD=2",
                 "RATE_LIMIT_PER_MIN=20", "TRUST_PROXY_HEADERS=true"):
        assert line in env.splitlines()
    ov = yaml.safe_load((ROOT / "docker-compose.override.example.yml").read_text())
    assert ov["services"]["ui"]["networks"]["ingress_default"]["aliases"] == ["docsift-ui"]
    assert ov["networks"]["ingress_default"]["external"] is True
    assert set(ov["services"]) == {"ui"}


def test_api_is_never_on_ingress_network():
    local = ROOT / "docker-compose.override.yml"
    files = [ROOT / "docker-compose.override.example.yml"] + ([local] if local.exists() else [])
    for f in files:
        ov = yaml.safe_load(f.read_text())
        assert set(ov["services"]) == {"ui"}, f
        assert "docsift-api" not in f.read_text(), f
    assert "ingress_default" not in str(compose()["services"]["api"])
    assert "docsift-api" not in (ROOT / "docs/deploy.md").read_text()
    if local.exists():
        assert yaml.safe_load(local.read_text()) == yaml.safe_load(
            (ROOT / "docker-compose.override.example.yml").read_text()
        )


def test_deploy_script_refuses_without_env_file():
    text = (ROOT / "deploy.sh").read_text()
    assert '[[ ! -f .env ]]' in text and "exit 1" in text
    assert text.index("exit 1") < text.index("exec docker compose")


def test_dockerfiles_run_unprivileged_and_dockerignore_present():
    for path in ("backend/Dockerfile", "ui/Dockerfile"):
        text = (ROOT / path).read_text()
        assert "FROM python:3.12-slim" in text
        assert re.search(r"^USER ", text, re.M), path
    ignore = (ROOT / ".dockerignore").read_text()
    # "docs" covers docs/private.
    for entry in (".git", ".superpowers", "**/.venv", "**/node_modules", "evals/dataset/real", "docs", ".env*"):
        assert entry in ignore.splitlines()


def test_docsift_conf_nginx_server_block():
    conf = (ROOT / "docs/ingress/docsift.conf").read_text()
    assert "server_name docsift.hamzacodes.dev;" in conf
    assert "client_max_body_size 6m;" in conf
    assert "proxy_set_header Upgrade $http_upgrade;" in conf
    assert "proxy_set_header Connection $docsift_connection_upgrade;" in conf
    assert "proxy_http_version 1.1;" in conf and "proxy_read_timeout 300s;" in conf
    assert "docsift-ui:8501" in conf
    assert "/etc/letsencrypt/live/hamzacodes.dev/fullchain.pem" in conf
    # Overwrite client-supplied IP headers with the trusted value.
    assert "proxy_set_header CF-Connecting-IP $docsift_client_ip;" in conf
    assert "proxy_set_header X-Forwarded-For $docsift_client_ip;" in conf
    maps = re.findall(r"^map\s+\S+\s+(\$\w+)", conf, re.M)
    assert maps and all(m.startswith("$docsift_") for m in maps)


def test_api_startup_ensures_bucket(monkeypatch, db_session):
    calls = []
    monkeypatch.setattr(storage, "ensure_bucket", lambda: calls.append(1))
    app = api_main.create_app()
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
    assert calls == [1]


def test_api_startup_survives_storage_outage(monkeypatch):
    def boom():
        raise RuntimeError("minio down")

    monkeypatch.setattr(storage, "ensure_bucket", boom)
    with TestClient(api_main.create_app()) as c:
        assert c.get("/health").status_code == 200


def test_ensure_bucket_is_bounded_when_storage_blackholed(monkeypatch):
    import time

    monkeypatch.setenv("S3_ENDPOINT", "http://10.255.255.1:9000")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        t = time.monotonic()
        try:
            storage.ensure_bucket()
        except Exception:
            pass
        assert time.monotonic() - t < 15
        t = time.monotonic()
        with TestClient(api_main.create_app()) as c:
            assert c.get("/health").status_code == 200
        assert time.monotonic() - t < 15
    finally:
        get_settings.cache_clear()


def test_compose_images_are_ghcr_sha_tags_with_local_default():
    s = compose()["services"]
    api = "ghcr.io/devhamza246/docsift-api:${DOCSIFT_IMAGE_TAG:-local}"
    assert s["api"]["image"] == api
    assert s["worker"]["image"] == s["maintenance"]["image"] == api  # one image, three commands
    assert s["ui"]["image"] == "ghcr.io/devhamza246/docsift-ui:${DOCSIFT_IMAGE_TAG:-local}"
    for name in ("api", "worker", "maintenance", "ui"):
        assert "build" in s[name]  # the local-build fallback keeps working


def test_deploy_script_pulls_ci_images_then_falls_back_to_build():
    text = (ROOT / "deploy.sh").read_text()
    assert "DOCSIFT_IMAGE_MODE" in text
    assert "git rev-parse HEAD" in text
    assert "git diff --quiet" in text  # a dirty checkout never claims a CI image
    assert "--no-build" in text
    assert "up -d --build --wait" in text
    assert text.index("--no-build") < text.index("up -d --build --wait")
    assert text.index("exit 1") < text.index("--no-build")


def test_ci_pushes_only_scanned_images_from_main():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "images:" in ci
    assert 'exit-code: "1"' in ci  # CRITICAL gate stays blocking
    assert "- image: api" in ci and "- image: ui" in ci  # pushed as docsift-<image>:<sha>
    assert "ghcr.io/devhamza246/docsift-${{ matrix.image }}:${{ github.sha }}" in ci
    assert ci.index("Gate ") < ci.index("Push ")
    assert "refs/heads/main" in ci[ci.index("Push "):]
