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

# Warn (names only) when a credential is missing or still the throwaway default from docker-compose.yml.
for pair in POSTGRES_PASSWORD=docsift S3_ACCESS_KEY=docsift S3_SECRET_KEY=docsift-secret; do
  name=${pair%%=*}
  value=$(sed -n "s/^${name}=//p" .env | tail -n 1)
  if [[ -z "$value" || "$value" == "${pair#*=}" ]]; then
    echo "deploy.sh: WARNING: $name in .env is missing or still the default" >&2
  fi
done

# Local development, or an emergency: build from the checkout, which skips CI's image scan.
if [[ "${DOCSIFT_IMAGE_MODE:-pull}" == build ]]; then
  echo "deploy.sh: building locally (DOCSIFT_IMAGE_MODE=build)" >&2
  DOCSIFT_IMAGE_TAG=local exec docker compose "${args[@]}" up -d --build --wait "$@"
fi

# Run the images CI built, scanned and pushed for this exact commit (ghcr.io/devhamza246/docsift-{api,ui}:<sha>;
# needs `docker login ghcr.io` on this host). Without them, stop: the running stack stays as it is.
stop() {
  echo "deploy.sh: $1 Nothing was changed. To build from this checkout instead: DOCSIFT_IMAGE_MODE=build ./deploy.sh" >&2
  exit 1
}
git diff --quiet HEAD || stop "This checkout has local edits, so no CI image matches it."
sha=$(git rev-parse HEAD)
DOCSIFT_IMAGE_TAG="$sha" docker compose "${args[@]}" pull --quiet api ui \
  || stop "No CI image for ${sha:0:12} (CI still running or failed, or not logged in to ghcr.io)."
for image in api ui; do
  docker image inspect "ghcr.io/devhamza246/docsift-$image:$sha" >/dev/null 2>&1 || stop "The $image image for ${sha:0:12} is missing."
done
echo "deploy.sh: deploying CI-built images for ${sha:0:12}"
DOCSIFT_IMAGE_TAG="$sha" exec docker compose "${args[@]}" up -d --no-build --wait "$@"
