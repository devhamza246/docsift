#!/usr/bin/env bash
# Deploy/update the demo as its own compose project: ./deploy.sh [extra `up` args]
#
# Reads secrets from .env. Two optional, git-ignored files layer on top when present:
#   deploy.env                   non-secret production overrides (ports, spend cap, rate limit, TRUST_PROXY_HEADERS)
#   docker-compose.override.yml  extra networks, e.g. attaching the UI to the ingress network
# See docs/deploy.md. Without them this is just `docker compose up` under the project name docsift-demo.
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f .env ]]; then
  echo "deploy.sh: .env is missing. Create it from .env.example and set POSTGRES_PASSWORD, ANTHROPIC_API_KEY, S3_ACCESS_KEY and S3_SECRET_KEY (see docs/deploy.md). Refusing to deploy with the throwaway compose defaults." >&2
  exit 1
fi

args=(-p docsift-demo)
args+=(--env-file .env)
[[ -f deploy.env ]] && args+=(--env-file deploy.env)
args+=(-f docker-compose.yml)
[[ -f docker-compose.override.yml ]] && args+=(-f docker-compose.override.yml)

exec docker compose "${args[@]}" up -d --build --wait "$@"
