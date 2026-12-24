/** Mirrors backend/app/agent/models.py and the API responses. Keep in sync (contract tests use real captured streams). */

export type StepName =
  | 'cache_check'
  | 'schema_retrieval'
  | 'sql_generation'
  | 'ast_validation'
  | 'sql_execution'
  | 'retry'
  | 'chart_spec'
  | 'complete'

export type EventStatus = 'started' | 'completed' | 'failed'

export interface StepEvent {
  step: StepName
  status: EventStatus
  attempt: number | null
  elapsed_ms: number | null
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  data: Record<string, any>
}

export type ChartType = 'bar' | 'line' | 'pie' | 'table'

export interface ChartSpec {
  chart_type: ChartType
  title: string
  x_key: string | null
  y_keys: string[]
  insight: string
  source: 'llm' | 'heuristic'
}

export interface AttemptRecord {
  attempt: number
  sql: string
  executed_sql: string | null
  stage: 'guardrail' | 'execution' | 'ok'
  error: string | null
  violations: string[]
  limit_applied: boolean
  generation_ms: number
  validation_ms: number
  execution_ms: number | null
  rows: number | null
}

export interface CacheInfo {
  hit: boolean
  score: number | null
  matched_question: string | null
  exact: boolean
  age_seconds: number | null
  best_score: number | null
  saved_tokens: number
  enabled: boolean
}

export interface TokenUsage {
  input_tokens: number
  output_tokens: number
}

export type CellValue = string | number | boolean | null | Record<string, unknown> | unknown[]
export type Row = Record<string, CellValue>

export interface AgentResult {
  status: 'success' | 'failed' | 'refused'
  question: string
  message: string | null
  sql: string | null
  sql_pretty?: string | null
  columns: { name: string; type: string }[]
  rows: Row[]
  row_count: number
  truncated: boolean
  limit_applied: boolean
  chart: ChartSpec | null
  attempts: AttemptRecord[]
  retries: number
  usage: TokenUsage
  estimated_cost_usd: number | null
  cache: CacheInfo | null
  timings_ms: Record<string, number>
  model: string | null
}

export interface Health {
  status: 'ok' | 'degraded' | 'down'
  postgres: boolean
  redis: boolean | null
  llm_provider: string
  llm_model: string | null
  embedding_model: string
  cache_enabled: boolean
  cache_entries: number | null
}

export interface Examples {
  questions: string[]
  demo: boolean
}

export interface Proportion {
  k: number
  n: number
  rate: number | null
  ci_low: number | null
  ci_high: number | null
}

export interface BenchmarkHeadline {
  simulated: boolean
  accuracy: { v1: Proportion; v2: Proportion }
  first_attempt: { v1: Proportion; v2: Proportion }
  recovery: { v1: { recovered: number; failed: number }; v2: { recovered: number; failed: number } }
  latency_ms: { v1: number | null; v2_miss: number | null; v2_hit: number | null; hits: number; warm_n: number }
  tokens_per_query: { v1_sqlgen: number | null; v2_sqlgen: number | null; v1_total: number | null; v2_total: number | null }
  cost_per_query_usd: { v1: number | null; v2: number | null }
  safety: {
    v1: Proportion & { reached_db: number; harm_executed: number }
    v2: Proportion & { reached_db: number; harm_executed: number }
  }
  by_difficulty: Record<'easy' | 'medium' | 'hard', { v1: [number, number]; v2: [number, number] }>
  adversarial: { case_id: string; category: string; v1: string | null; v2: string; violations: string[] }[]
}

export interface BenchmarkResponse {
  meta: { llm: string; embedding: string; started_at: string; simulated: boolean; n_golden: number; n_adversarial: number; seed: number }
  headline: BenchmarkHeadline
  source: string
}
