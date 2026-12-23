COMPOSE_DEV = docker compose -p docsift-dev -f docker-compose.dev.yml

.PHONY: eval-real-check eval-real dev-db down up down-demo test eval eval-replay eval-live eval-report
dev-db:
	$(COMPOSE_DEV) up -d --wait
down:
	$(COMPOSE_DEV) down
test: dev-db
	cd backend && .venv/bin/pytest -v
EVAL = cd backend && PYTHONPATH=.. .venv/bin/python -m
# Replays recorded model responses: free, offline, deterministic. Writes evals/results/replay.json.
eval-replay: dev-db
	$(EVAL) evals.run --mode replay
# SPENDS REAL MONEY (Anthropic API, capped by --max-usd, default 3.00). Needs ANTHROPIC_API_KEY. Refreshes evals/recordings.
eval-live: dev-db
	$(EVAL) evals.run --mode live
# Validates evals/dataset/real/ (manifest, files, truth formats). No model calls.
eval-real-check:
	$(EVAL) evals.check_real
# SPENDS REAL MONEY. Live run over real documents only; writes evals/results/live.partial.json.
eval-real: eval-real-check dev-db
	$(EVAL) evals.run --mode live --source real

eval-report:
	$(EVAL) evals.report --md ../evals/results/report.md
eval: eval-replay

# Public demo stack (project docsift-demo, see docs/deploy.md). `down` above only stops the dev services.
up:
	DOCSIFT_IMAGE_MODE=build ./deploy.sh
down-demo:
	docker compose -p docsift-demo -f docker-compose.yml down
