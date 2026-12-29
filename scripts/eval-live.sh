#!/usr/bin/env bash
# SPENDS REAL MONEY. Runs the live eval in throwaway containers, on a machine that has the docsift-api image and a key.
#   scripts/eval-live.sh ENV_FILE IMAGE MAX_USD [evals.run options]
# Only ANTHROPIC_API_KEY is read from ENV_FILE; it is never printed. Recordings that still match are reused (--resume),
# so a stopped run is not paid for twice. The database and the storage are new and are removed at the end.
set -euo pipefail
env_file=$(realpath "$1") image=$2 max_usd=$3
shift 3
cd "$(dirname "$0")/.."
key=$(sed -n 's/^ANTHROPIC_API_KEY=//p' "$env_file" | tail -n 1 | tr -d "\"'\r")
[ -n "$key" ] || { echo "no ANTHROPIC_API_KEY in $env_file" >&2; exit 2; }
minio=$(sed -n 's/^ *image: \(bitnamilegacy\/minio@sha256:[0-9a-f]*\).*/\1/p' docker-compose.yml)
net="docsift-eval-$$"
cleanup() {
  code=$?
  if [ "$code" -ne 0 ] && [ "$code" -ne 3 ]; then # say why, before the containers are gone
    docker ps -a --filter "name=$net" --format '{{.Names}}: {{.Status}}' >&2 || true
    docker logs --tail 15 "$net-s3" >&2 || true
  fi
  docker rm -fv "$net-run" "$net-pg" "$net-s3" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap "exit 129" HUP INT TERM
docker network create "$net" >/dev/null
docker run -d --name "$net-pg" --network "$net" --network-alias pg --tmpfs /var/lib/postgresql/data \
  -e POSTGRES_USER=docsift -e POSTGRES_PASSWORD=docsift -e POSTGRES_DB=docsift postgres:16-alpine >/dev/null
docker run -d --name "$net-s3" --network "$net" --network-alias s3 \
  -e MINIO_ROOT_USER=docsift -e MINIO_ROOT_PASSWORD=docsift-secret "$minio" >/dev/null
for _ in $(seq 60); do
  if docker exec "$net-pg" pg_isready -q -h 127.0.0.1 -U docsift -d docsift \
    && docker exec "$net-s3" curl -fsS http://127.0.0.1:9000/minio/health/live >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[ "${ready:-}" ] || { echo "the test database or storage did not start" >&2; exit 1; }
export ANTHROPIC_API_KEY=$key # passed by name below, so the value is on no command line
docker run --rm --name "$net-run" --network "$net" --user "$(id -u):$(id -g)" -v "$PWD:/src" -w /src/backend \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/src/backend:/src -e ANTHROPIC_API_KEY \
  -e DATABASE_URL=postgresql+psycopg://docsift:docsift@pg:5432/docsift -e S3_ENDPOINT=http://s3:9000 \
  "$image" sh -c 'python /src/scripts/wait_for_storage.py && exec python -m evals.run --mode live --resume "$@"' \
  eval --max-usd "$max_usd" "$@" &
wait $! # in the background, so that stopping this script stops the paid container at once
