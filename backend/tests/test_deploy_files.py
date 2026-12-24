"""Static checks on the deployment files (no Docker needed)."""

import os
import re
import signal
import subprocess
from pathlib import Path

import pytest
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


def _run_deploy(tmp_path, *, pull_ok=True, dirty=False, env=None, dotenv="POSTGRES_PASSWORD=x\nS3_ACCESS_KEY=y\nS3_SECRET_KEY=z\n"):
    """Run deploy.sh in a scratch git checkout against a fake docker; returns (result, docker calls)."""
    import os
    import shutil
    import subprocess

    repo, fake = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    fake.mkdir()
    shutil.copy(ROOT / "deploy.sh", repo)
    (repo / ".gitignore").write_text(".env\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], cwd=repo, check=True)
    (repo / ".env").write_text(dotenv)
    if dirty:
        (repo / "deploy.sh").write_text((repo / "deploy.sh").read_text() + "\n# edited\n")
    log = tmp_path / "calls"
    log.write_text("")
    (fake / "docker").write_text(
        f'#!/bin/sh\necho "$DOCSIFT_IMAGE_TAG $*" >> {log}\ncase "$*" in *" pull "*) exit {0 if pull_ok else 1};; esac\n')
    (fake / "docker").chmod(0o755)
    base = {k: v for k, v in os.environ.items() if not k.startswith("DOCSIFT_")}
    r = subprocess.run(["bash", "deploy.sh"], cwd=repo, capture_output=True, text=True,
                       env={**base, "PATH": f"{fake}:{os.environ['PATH']}", **(env or {})})
    return r, log.read_text().splitlines()


def test_deploy_runs_the_ci_image_of_the_commit(tmp_path):
    r, calls = _run_deploy(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "up -d --no-build --wait" in calls[-1] and re.match(r"[0-9a-f]{40} ", calls[-1])
    assert "WARNING" not in r.stderr


@pytest.mark.parametrize("kw", [{"pull_ok": False}, {"dirty": True}])
def test_deploy_stops_when_there_is_no_scanned_image(tmp_path, kw):
    r, calls = _run_deploy(tmp_path, **kw)
    assert r.returncode == 1 and not any(" up " in c for c in calls)
    assert "DOCSIFT_IMAGE_MODE=build" in r.stderr


def test_deploy_builds_locally_only_on_request(tmp_path):
    r, calls = _run_deploy(tmp_path, dirty=True, env={"DOCSIFT_IMAGE_MODE": "build"})
    assert r.returncode == 0 and len(calls) == 1
    assert calls[0].startswith("local ") and "up -d --build --wait" in calls[0]


def test_deploy_warns_about_default_credentials_without_printing_them(tmp_path):
    r, _ = _run_deploy(tmp_path, dotenv="POSTGRES_PASSWORD=docsift\nS3_ACCESS_KEY=mine\nS3_SECRET_KEY=\n")
    assert r.returncode == 0
    assert "WARNING" in r.stderr and "POSTGRES_PASSWORD" in r.stderr and "S3_SECRET_KEY" in r.stderr
    assert "S3_ACCESS_KEY" not in r.stderr and "mine" not in r.stderr


def test_ci_pushes_only_scanned_images_from_main():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "images:" in ci
    assert 'exit-code: "1"' in ci  # CRITICAL gate stays blocking
    assert "- image: api" in ci and "- image: ui" in ci  # pushed as docsift-<image>:<sha>
    assert "ghcr.io/devhamza246/docsift-${{ matrix.image }}:${{ github.sha }}" in ci
    assert ci.index("Gate ") < ci.index("Push ")
    assert "refs/heads/main" in ci[ci.index("Push "):]


def test_celery_health_checks_are_light_and_never_outlive_their_docker_timeout(tmp_path):
    """Docker only kills the shell of a check that times out. On a busy server the `celery` processes left behind,
    each with the whole app loaded, piled up until the worker containers hit their memory limits."""
    fake = tmp_path / "celery"
    fake.write_text(f'#!/bin/sh\necho "$$ $@" >> {tmp_path}/calls\nexec sleep 60\n')
    fake.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOSTNAME": "h", "REDIS_URL": "redis://redis:6379/0"}
    checks = [compose()["services"][name]["healthcheck"] for name in ("worker", "maintenance")]
    procs = []
    for check in checks:
        kind, command = check["test"]
        assert kind == "CMD-SHELL"
        procs.append(subprocess.Popen(["sh", "-c", command.replace("$$", "$")], env=env))
    try:
        for check, proc in zip(checks, procs):
            # Five seconds to spare: on a loaded host the check itself starts late.
            assert proc.wait(timeout=int(check["timeout"].removesuffix("s")) - 5) != 0
        calls = [line.split(" ", 1) for line in (tmp_path / "calls").read_text().splitlines()]
        assert len(calls) == 2
        for pid, args in calls:
            assert not Path(f"/proc/{pid}").exists(), "the check left its celery process running"
            assert "inspect ping" in args and "celery@h" in args
            assert "-A" not in args.split(), "loads the whole app (about 175 MB) on every check"
    finally:
        for proc in procs:
            proc.kill()
        for line in (tmp_path / "calls").read_text().splitlines():
            try:
                os.kill(int(line.split()[0]), signal.SIGKILL)
            except ProcessLookupError:
                pass
