# Docsift CI-built images Implementation Plan

> **For agentic workers:** use superpowers:executing-plans.

**Goal:** Server deploys pull scanned images CI built for the commit instead of building on the NUC.

**Architecture:** CI `images` job builds `backend/Dockerfile` and `ui/Dockerfile` (buildx GHA cache), Trivy CRITICAL gate (blocking), pushes `ghcr.io/devhamza246/docsift-{api,ui}:<sha>` on main only. Compose names those images with `${DOCSIFT_IMAGE_TAG:-local}` (api and worker share `docsift-api`). `deploy.sh` pulls the checkout's HEAD sha and runs `up --no-build`; any pull failure, dirty tree, or `DOCSIFT_IMAGE_MODE=build` falls back to the old `--build`.

**Same pattern as:** shortlist PR 23, dossier PR 13, portfolio PR 83/84.

## Global Constraints
- No new dependencies, no migrations, no registry credentials touched, tests not disabled.
- `deploy.sh` keeps refusing without `.env`; fallback keeps `up -d --build --wait`.

## Review Focus
- Image missing for HEAD (CI not finished): falls back to build.
- Uncommitted changes in the server checkout: falls back (sha would not match the code).
- Worker and api must run the same image.

### Task 1: Tests first (`backend/tests/test_deploy_files.py`)
- [ ] compose images are `ghcr.io/devhamza246/docsift-api:${DOCSIFT_IMAGE_TAG:-local}` (api, worker) and `docsift-ui` (ui); build blocks kept.
- [ ] deploy.sh has pull path (`--no-build`, `DOCSIFT_IMAGE_MODE`, sha tag, dirty-tree check) before the `--build` fallback.
- [ ] ci.yml: `images` job, CRITICAL gate `exit-code: "1"`, push only on main after the gate.

### Task 2: Implement compose, deploy.sh, ci.yml, docs/deploy.md
- [ ] Make tests pass; run `pytest backend/tests/test_deploy_files.py`, `docker compose config -q`, `bash -n deploy.sh`.

### Task 3: PR, CI green, merge, server rollback tag, deploy, smoke check, timings.
