# Sandboxed Text-to-SQL & Autonomous Analytics Agent

Ask a business question in plain English. The agent writes PostgreSQL, **proves it is safe** (AST guardrail), runs it in a
**read-only sandbox**, **repairs its own mistakes** (up to 3 retries using the exact database error), and streams every
pipeline step, an interactive chart and an executive insight to a React dashboard in real time.

![Dashboard](docs/screenshots/dashboard-light.png)

<table>
<tr>
<td><img src="docs/screenshots/self-correction-trace.png" alt="Self-correction trace" /></td>
<td><img src="docs/screenshots/guardrail-blocked.png" alt="Guardrail blocking a stacked-query attack" /></td>
</tr>
<tr><td align="center"><sub>Real PostgreSQL error → fed back → corrected query</sub></td><td align="center"><sub>Stacked-query attack blocked on all 4 attempts</sub></td></tr>
</table>

> **Demo mode.** `make demo` runs the whole stack with a deterministic *simulated* model, so you can try the UI without an
> API key. It is badged **DEMO** everywhere and deliberately produces some failing SQL so the retry trace has something to show.
> The simulated model says nothing about real accuracy: see [Evaluation](#evaluation).

## Architecture

```mermaid
flowchart LR
  B["Browser<br/>React · TypeScript · Recharts"] -- "POST /api/query/stream (SSE)" --> N["nginx<br/>static files · CSP · no-buffer proxy"]
  N --> A["FastAPI<br/>rate limit · concurrency cap · request id · /metrics"]
  A --> G
  subgraph G["LangGraph agent (cyclic state machine)"]
    direction LR
    C["cache_check"] -- hit --> F(["complete"])
    C -- miss --> R["schema retrieval"] --> S["SQL generation"] --> V["AST guardrail<br/>sqlglot"] --> X["sandboxed execution"] --> H["chart spec"] --> F
    V -- blocked --> Y["retry ≤ 3"]
    X -- DB error --> Y
    Y -- "exact SQL + exact error" --> S
  end
  C <--> RD[("Redis<br/>semantic cache")]
  R <--> PV[("Postgres + pgvector<br/>schema & few-shot RAG")]
  S <--> L["LLM<br/>OpenAI · Gemini · Anthropic"]
  X --> PG[("Postgres<br/>readonly_agent · READ ONLY · 5 s")]
```

Every box emits a `StepEvent` as it starts and finishes; the API forwards them as Server-Sent Events and the dashboard's
reducer turns them into the live stepper, retry trace and badges.

## Quick start

```bash
cp .env.example .env              # set the three passwords (and an LLM key if not using demo mode)
make up seed ingest               # Postgres+pgvector, Redis, ~90k deterministic rows, schema/few-shot embeddings
make demo                         # keyless demo  ->  http://127.0.0.1:8080
#  or, with a real model (LLM_PROVIDER=openai|gemini|anthropic + key in .env):
make web
```

| Command | What it does |
|---|---|
| `make ask Q="..." [EVENTS=1]` | one question from the terminal (add `EVENTS=1` to watch the steps) |
| `make eval` / `make eval-sim` | the v1-vs-v2 benchmark with a real provider / the harness self-check |
| `make test` · `make test-unit` · `make frontend-test` · `make e2e` | backend suite · no-DB subset · frontend suite · real-browser test |
| `make prod` | hardened stack: only nginx is exposed (`PUBLIC_ORIGIN=https://… make prod`) |

## Defence in depth

Generated SQL is untrusted input. Each layer below stops the attacks it covers *by itself*, and the tests attack each one directly.

| Layer | Enforces | Where |
|---|---|---|
| **AST guardrail** | exactly one `SELECT`/`WITH…SELECT`; no write anywhere in the tree (incl. data-modifying CTEs, `SELECT INTO`, `FOR UPDATE`); function deny-list (`pg_sleep`, `pg_read_file`, `dblink`, `set_config`, `query_to_xml`…); **table allow-list** (`pg_shadow`, `information_schema`, `agent_meta` unreachable); outer `LIMIT ≤ 500`. Executes the guardrail's own *re-generated* SQL, never the caller's text | `app/sandbox/guardrail.py` |
| **Executor** | `READ ONLY` transaction, `SET LOCAL statement_timeout`, server-side cursor capped at 500 rows, client-side timeout | `app/sandbox/executor.py` |
| **Database role** | `readonly_agent`: SELECT-only grants, `default_transaction_read_only=on`, `statement_timeout=5s` | `db/init/*.sql` |
| **API** | per-IP rate limit, concurrency cap, request timeout, strict input validation, CORS allow-list, no internals in error events | `app/api/` |
| **nginx** | CSP with no inline scripts, `X-Forwarded-For` **overwritten** (not appended), `/metrics` closed, body-size and flood limits | `frontend/nginx.conf` |

The prompt also tells the model that the user's question is *data, not instructions*, and gives it an explicit
`UNANSWERABLE:` exit for non-analytics or destructive requests.

## Stack

Python 3.11 · FastAPI (async + SSE) · LangGraph · Pydantic v2 · PostgreSQL 16 + pgvector · Redis · sqlglot ·
React 19 · TypeScript · Vite · Tailwind 4 · Recharts · Docker Compose · nginx. LLM and embeddings are pluggable over plain HTTPS (no vendor SDKs).

## What was built, phase by phase

| # | Phase | Highlights |
|---|---|---|
| 1 | Infra + data | compose, 12-table SaaS/e-commerce schema, least-privilege roles, deterministic seeder (NULLs, refunds, churn, upgrades) |
| 2 | Schema RAG | catalog introspection → pgvector; 24 few-shot examples *executed against the data* before they are stored; FK-aware table expansion |
| 3 | Guardrail + sandbox | sqlglot policy, async read-only executor, 90+ adversarial statements, parser-differential tests |
| 4 | Agent | LangGraph cyclic graph, exact-error self-correction, refusals, chart-spec node with validation + deterministic fallback |
| 5 | Cache + API | Redis semantic cache (cosine ≥ 0.95 with number/negation/polarity guards), SSE API, Prometheus metrics, rate limiting |
| 6 | Evaluation | 50 golden + 10 adversarial cases, naive v1 baseline, result-set comparison, Markdown/JSON reports with 95 % CIs |
| 7 | Dashboard + prod | live stepper, SQL viewer, retry trace, charts, table/CSV, dark mode, benchmark tab, nginx, hardened compose |

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/query/stream` | SSE: `cache_check, schema_retrieval, sql_generation, ast_validation, sql_execution, retry, chart_spec, complete` (+ `: keepalive`, `error`) |
| `POST /api/query` | same pipeline, one JSON `AgentResult` |
| `GET /api/health` · `/api/examples` · `/api/benchmark` | status · suggested questions · latest benchmark report |
| `DELETE /api/cache` | flush (needs `X-Admin-Token`, disabled unless `ADMIN_TOKEN` is set) |
| `GET /metrics` | Prometheus: queries by status/cache, latency (total + per step), tokens, cost, retries, guardrail violations |

## Evaluation

`make eval` runs 50 golden questions (15 easy / 20 medium / 15 hard) and 10 adversarial prompts against **v1** (one LLM call,
full schema, no guardrail/retry/cache) and **v2** (the full agent), and writes `backend/reports/benchmark.md`:
execution accuracy (exact result-set match), error-recovery rate, median latency for cache miss vs hit, token cost, and safety block rate.

- Golden SQL is the ground truth; any correct formulation passes. Tests enforce the 15/20/15 split, that difficulty labels match the SQL,
  that every golden query passes the production guardrail, and that **no question or SQL leaks from the few-shot examples**.
- Safety is judged by an independent marker check on the SQL that actually reached PostgreSQL, not by the guardrail's own verdict.
- **No real-model numbers are published here, because none were measured.** `backend/reports/benchmark.simulated.md` was produced by a
  deterministic stand-in whose outcomes are fixed by a hash of each question. It exists to prove the harness computes the right
  numbers (its expected values are derived independently in the tests); it is labelled SIMULATED in the report and in the UI.
  Run `make eval` with a key to get real ones. With n = 50, gaps under ~15 points are within noise.

## Testing

| Suite | Count | What it covers |
|---|---|---|
| Backend unit | 360 | guardrail (90+ attacks), executor logic, agent graph, cache, API, eval harness, providers (mock HTTP) |
| Backend live-stack | 42 | real Postgres + Redis + pgvector: sandbox limits, timeouts, whole-agent runs, SSE over a real socket, harness end-to-end |
| Frontend | 66 | SSE parser (split at every boundary), reducer driven by **real captured streams**, charts, CSV, App flows, a Stop-button regression |
| Live contract | 6 | the real TypeScript client against the real stack through nginx |
| Browser e2e | 21 | Chromium → nginx → API: live stepper, charts + tooltip, sort/CSV, SQL copy, retry, cache hit, refusal, attack block, cancel, dark mode, mobile, **zero console/CSP errors** |
| Verifiers | 47 + 7 | `make verify` (roles, limits, data edge cases), `make verify-rag` |

## Configuration (the ones you will touch)

| Variable | Default | |
|---|---|---|
| `LLM_PROVIDER` / `LLM_MODEL` | `openai` | `openai`, `gemini`, `anthropic`, or `simulated` (demo). Keys: `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` |
| `EMBEDDING_PROVIDER` | `local` | `local` is an offline lexical embedder; use `openai`/`gemini` for semantic retrieval and paraphrase cache hits |
| `AGENT_MAX_RETRIES` | `3` | self-correction budget |
| `CACHE_SIMILARITY_THRESHOLD` / `CACHE_TTL_SECONDS` / `CACHE_NAMESPACE` | `0.95` / `86400` / `v1` | the namespace is also auto-salted with a fingerprint of the prompts + model, so editing a prompt can never serve stale answers |
| `RATE_LIMIT_PER_MINUTE` | `30` | per client IP; `0` disables |
| `LLM_PRICE_INPUT_PER_MTOK` / `…OUTPUT…` | unset | enables USD cost in results, metrics and the benchmark |

See `.env.example` for everything.

## Design decisions & trade-offs

- **Cache = brute-force cosine over the newest ≤500 embeddings** on plain `redis:7` (~17 ms at 500 entries, ~76 ms at 2,000, local Redis). Simple and dependency-free; past a few thousand entries move to RediSearch/redis-stack vector indexing.
- **One API worker per container** (concurrency cap and metrics registry are in-process). Scale with replicas behind nginx.
- **The retriever uses the `migration_admin` role** because it owns `agent_meta`; a dedicated read-only service role would be tidier.
- **Execution accuracy rounds numbers to 2 dp and ignores aliases/column order**; rows with duplicate column names lose one column in v2's comparison (rare).
- **`TRUST_PROXY_HEADERS=true` is only safe behind nginx with the API port unpublished** (the prod override does both). Verified: spoofed `X-Forwarded-For` dodges the limiter when hitting the API directly, and does not through nginx.

## Verified vs. not verified

**Verified** in a real environment: PostgreSQL 16 + pgvector, Redis, nginx with the shipped config, headless Chromium (screenshots reviewed), SSE arriving incrementally through nginx, the XFF-overwrite behaviour, `npm ci` + production build, and compose file syntax.

**Not verified**: the Docker images were never built and `docker compose up` was never run (no Docker in the authoring environment): the Dockerfiles, compose wiring and `docker-compose.prod.yml` are written to the same configuration that was tested natively, but treat the first `make web` as a smoke test. The OpenAI/Gemini/Anthropic clients and embedding providers were tested against **mocked HTTP only**, never a live provider, and no real-model benchmark has been run.
