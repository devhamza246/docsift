# docsift
Purpose: Turns PDF invoices/receipts/agreements into database rows with per-field confidence, quotes and a review queue.
Stack: FastAPI + Celery + Postgres + MinIO (backend/), Streamlit UI (ui/), Anthropic models, Docker Compose.

## Commands
- Install: `pip install -e "backend[dev]"`; UI tests: `pip install -r ui/requirements-dev.txt`
- Run: `make dev-db` (dev Postgres/MinIO), then run backend from backend/; demo stack: `make up` (local build)
- Test: `make test` (or `cd backend && pytest -v`); UI: `pytest ui/tests -q`; eval gate: `make eval-replay`
- Lint/format: none configured; CI also validates compose files (`docker compose -f docker-compose.yml config -q`) and `bash -n deploy.sh`
- Single test: `cd backend && pytest tests/<file>.py::<test> -v`

## Conventions
- Eval replay is free, offline and deterministic; keep recordings in evals/recordings in step with prompt and tool schema changes (both are part of the recording key). Replay uses the models in evals/recordings/models.json, so it does not measure a newer configured model.
- Live demo has no auth, a 5 MB / 5 page limit, spend cap and scheduled reset; don't weaken them.
- Deploy is manual on the server after CI on main is green: `git pull && ./deploy.sh` (pulls the CI images, stops if there are none). New ui/*.py files must be added to the COPY line in ui/Dockerfile.
- Open uploaded files only through `app/pipeline/isolated.py` (or `ui/render.py`), never with PyMuPDF in-process.

## Never
- Run `make eval-live` / `eval-real` (spends real money) unless asked.
- Commit .env, deploy.env or uploaded documents.

Superpowers rules from the workspace CLAUDE.md apply here too.
