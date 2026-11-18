COMPOSE_DEV = docker compose -p docsift-dev -f docker-compose.dev.yml

.PHONY: dev-db down test eval
dev-db:
	$(COMPOSE_DEV) up -d --wait
down:
	$(COMPOSE_DEV) down
test: dev-db
	cd backend && .venv/bin/pytest -v
# Runs the eval harness (added in a later task).
eval: dev-db
	cd backend && PYTHONPATH=.. .venv/bin/python -m evals.run
