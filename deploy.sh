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

# Prefer the images CI built, scanned and pushed for this exact commit (ghcr.io/devhamza246/docsift-{api,ui}:<sha>;
# needs `docker login ghcr.io` on this host). Anything that stops that (not logged in, CI has not published the
# commit yet, a dirty checkout, DOCSIFT_IMAGE_MODE=build) falls back to building from the checkout.
pull_ci_images() {
  [[ "${DOCSIFT_IMAGE_MODE:-pull}" != build ]] || return 1
  git diff --quiet HEAD 2>/dev/null || return 1   # local edits: the SHA tag would not match this code
  sha=$(git rev-parse HEAD 2>/dev/null) || return 1
  DOCSIFT_IMAGE_TAG="$sha" docker compose "${args[@]}" pull --quiet api ui || return 1
  local image
  for image in api ui; do
    docker image inspect "ghcr.io/devhamza246/docsift-$image:$sha" >/dev/null 2>&1 || return 1
  done
}

if pull_ci_images; then
  echo "deploy.sh: deploying CI-built images for ${sha:0:12}"
  DOCSIFT_IMAGE_TAG="$sha" exec docker compose "${args[@]}" up -d --no-build --wait "$@"
fi
echo "deploy.sh: CI images unavailable or disabled; building locally" >&2
DOCSIFT_IMAGE_TAG=local exec docker compose "${args[@]}" up -d --build --wait "$@"
