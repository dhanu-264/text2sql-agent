.PHONY: up down reset seed verify test psql psql-ro logs ingest verify-rag retrieve sql test-unit ask api stream eval eval-sim web demo e2e frontend-test prod

up:        ## start Postgres + Redis
	docker compose up -d --wait postgres redis

down:      ## stop containers (keep data)
	docker compose down

reset:     ## DESTROY data volume and re-run init scripts
	docker compose down -v
	docker compose up -d --wait postgres redis

seed:      ## load deterministic synthetic data (as migration_admin)
	docker compose --profile tools run --rm --build seeder

verify:    ## run Phase 1 verification checks (as readonly_agent)
	docker compose --profile tools run --rm seeder python -m app.db.verify

ingest:    ## embed schema + few-shot examples into pgvector (idempotent)
	docker compose --profile tools run --rm seeder python -m app.rag.ingest

verify-rag: ## Phase 2 checks: stored rows, role isolation, retrieval recall
	docker compose --profile tools run --rm seeder python -m app.rag.verify

retrieve:  ## usage: make retrieve Q="monthly revenue by plan"
	docker compose --profile tools run --rm seeder python -m app.rag.retrieve "$(Q)"

test:      ## all tests (integration tests run because the DB is reachable)
	docker compose --profile tools run --rm seeder pytest -q

test-unit: ## pure unit tests only, no DB
	docker compose --profile tools run --rm seeder pytest -q -m "not integration"

sql:       ## usage: make sql Q="SELECT count(*) FROM users"  (guardrail + sandbox)
	docker compose --profile tools run --rm seeder python -m app.sandbox.run "$(Q)"

ask:       ## usage: make ask Q="monthly paid revenue"  (needs an LLM key in .env; add EVENTS=1 to stream steps)
	docker compose --profile tools run --rm seeder python -m app.agent.ask "$(Q)" $(if $(EVENTS),--events,)

api:       ## build + start the FastAPI service on http://127.0.0.1:8000  (run `make seed ingest` first)
	docker compose up -d --build --wait api

stream:    ## usage: make stream Q="monthly paid revenue"  (SSE from the running API)
	curl -sN -X POST http://127.0.0.1:8000/api/query/stream -H 'content-type: application/json' -d '{"question": "$(Q)"}'

eval:      ## REAL benchmark: 50 golden + 10 adversarial, v1 vs v2 (needs LLM key; ~130 LLM calls) -> backend/reports/benchmark.md
	docker compose --profile tools run --rm seeder python -m app.eval.run

eval-sim:  ## harness self-check with a deterministic simulated model (no API key; NOT a model benchmark)
	docker compose --profile tools run --rm seeder python -m app.eval.run --simulate --out reports/benchmark.simulated.md --json-out reports/benchmark.simulated.json

web:       ## build + start the dashboard and API  ->  http://127.0.0.1:8080   (run `make seed ingest` first)
	docker compose up -d --build --wait api web

demo:      ## same, but with the keyless simulated model (clearly badged DEMO in the UI)
	LLM_PROVIDER=simulated docker compose up -d --build --wait api web

prod:      ## hardened stack: only nginx exposed. needs PUBLIC_ORIGIN, e.g. PUBLIC_ORIGIN=https://analytics.example.com make prod
	docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build --wait

frontend-test: ## typecheck + 66 component/unit tests (no backend needed)
	cd frontend && npm ci && npm run typecheck && npm test

e2e:       ## real-browser test against a running DEMO stack (pip install playwright && playwright install chromium)
	python scripts/e2e_smoke.py http://127.0.0.1:8080

psql:      ## superuser shell
	docker compose exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

psql-ro:   ## shell as the sandbox role
	docker compose exec postgres sh -c 'psql -U readonly_agent -d "$$POSTGRES_DB"'

logs:
	docker compose logs -f postgres
