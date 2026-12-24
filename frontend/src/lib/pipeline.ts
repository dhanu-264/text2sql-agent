import type { AgentResult, AttemptRecord, CacheInfo, StepEvent, StepName } from '../types'

export type StepStatus = 'pending' | 'running' | 'done' | 'failed' | 'skipped'

export interface StepState {
  status: StepStatus
  elapsedMs?: number
  /** Last event payload for this step (tooltips / details). */
  data?: StepEvent['data']
  /** How many times this step has run (SQL generation repeats on retries). */
  runs: number
}

export interface Violation {
  code: string
  message: string
}

export type AttemptOutcome = 'running' | 'ok' | 'blocked' | 'db_error' | 'refused' | 'no_sql'

export interface Attempt {
  n: number
  sql?: string
  refusal?: string | null
  generationMs?: number
  validation?: { allowed: boolean; violations: Violation[]; error?: string; executedSql?: string; limitApplied?: boolean; ms?: number }
  execution?: { ok: boolean; rowCount?: number; error?: string; kind?: string; ms?: number }
  outcome: AttemptOutcome
  /** True when reconstructed from a cached result (it ran when the answer was first generated). */
  recorded?: boolean
}

export interface PipelineState {
  phase: 'idle' | 'running' | 'done' | 'error' | 'cancelled'
  question: string
  steps: Record<StepName, StepState>
  attempts: Attempt[]
  retries: number
  cache: Pick<CacheInfo, 'hit' | 'enabled'> & { score?: number; matchedQuestion?: string; bestScore?: number | null; exact?: boolean; ageSeconds?: number } | null
  result: AgentResult | null
  error: string | null
  startedAt: number | null
  finishedAt: number | null
}

export const STEP_ORDER: StepName[] = [
  'cache_check', 'schema_retrieval', 'sql_generation', 'ast_validation', 'sql_execution', 'retry', 'chart_spec', 'complete',
]
export const STEP_LABELS: Record<StepName, string> = {
  cache_check: 'Cache check',
  schema_retrieval: 'Schema retrieval',
  sql_generation: 'SQL generation',
  ast_validation: 'AST validation',
  sql_execution: 'Sandboxed execution',
  retry: 'Self-correction',
  chart_spec: 'Chart spec',
  complete: 'Complete',
}
const SKIPPABLE_ON_HIT: StepName[] = ['schema_retrieval', 'sql_generation', 'ast_validation', 'sql_execution', 'retry', 'chart_spec']

const blankSteps = (): Record<StepName, StepState> =>
  Object.fromEntries(STEP_ORDER.map((s) => [s, { status: 'pending', runs: 0 }])) as Record<StepName, StepState>

export const initialState: PipelineState = {
  phase: 'idle', question: '', steps: blankSteps(), attempts: [], retries: 0, cache: null, result: null, error: null,
  startedAt: null, finishedAt: null,
}

export type Action =
  | { type: 'start'; question: string; now?: number }
  | { type: 'event'; event: StepEvent; now?: number }
  | { type: 'stream_error'; message: string; now?: number }
  | { type: 'cancelled'; now?: number }
  | { type: 'reset' }

function setStep(state: PipelineState, name: StepName, patch: Partial<StepState>): PipelineState {
  return { ...state, steps: { ...state.steps, [name]: { ...state.steps[name], ...patch } } }
}

function upsertAttempt(attempts: Attempt[], n: number, patch: Partial<Attempt>): Attempt[] {
  const i = attempts.findIndex((a) => a.n === n)
  if (i === -1) return [...attempts, { n, outcome: 'running', ...patch }]
  return attempts.map((a, j) => (j === i ? { ...a, ...patch } : a))
}

export function reducer(state: PipelineState, action: Action): PipelineState {
  switch (action.type) {
    case 'reset':
      return initialState
    case 'start':
      return { ...initialState, steps: blankSteps(), phase: 'running', question: action.question, startedAt: action.now ?? Date.now() }
    case 'stream_error':
      return { ...state, phase: 'error', error: action.message, finishedAt: action.now ?? Date.now(), steps: markRunning(state.steps, 'failed') }
    case 'cancelled':
      return { ...state, phase: 'cancelled', finishedAt: action.now ?? Date.now(), steps: markRunning(state.steps, 'pending') }
    case 'event':
      return applyEvent(state, action.event, action.now ?? Date.now())
  }
}

function markRunning(steps: PipelineState['steps'], to: StepStatus): PipelineState['steps'] {
  return Object.fromEntries(Object.entries(steps).map(([k, v]) => [k, v.status === 'running' ? { ...v, status: to } : v])) as PipelineState['steps']
}

function applyEvent(state: PipelineState, ev: StepEvent, now: number): PipelineState {
  const { step, status, data } = ev
  const attemptN = ev.attempt ?? Math.max(1, state.attempts.length)
  const runs = state.steps[step].runs
  if (status === 'started') {
    let s = setStep(state, step, { status: 'running', runs: runs + 1 })
    if (step === 'sql_generation') s = { ...s, attempts: upsertAttempt(s.attempts, attemptN, {}) }
    return s
  }
  const stepPatch: Partial<StepState> = { status: status === 'failed' ? 'failed' : 'done', elapsedMs: ev.elapsed_ms ?? undefined, data }
  let s = setStep(state, step, stepPatch)

  switch (step) {
    case 'cache_check': {
      const hit = Boolean(data.hit)
      s = { ...s, cache: { hit, enabled: data.enabled !== false, score: data.score, matchedQuestion: data.matched_question, bestScore: data.best_score ?? null,
        exact: data.exact, ageSeconds: data.age_seconds } }
      if (hit) for (const name of SKIPPABLE_ON_HIT) s = setStep(s, name, { status: 'skipped' })
      return s
    }
    case 'sql_generation': {
      const refusal: string | null = data.refusal ?? null
      const sql: string | undefined = data.sql ?? undefined
      const outcome: AttemptOutcome = refusal ? 'refused' : sql ? 'running' : 'no_sql'
      return { ...s, attempts: upsertAttempt(s.attempts, attemptN, { sql, refusal, generationMs: ev.elapsed_ms ?? undefined, outcome }) }
    }
    case 'ast_validation': {
      if (status === 'failed') {
        const validation = { allowed: false, violations: (data.violations ?? []) as Violation[], error: data.error as string | undefined, ms: ev.elapsed_ms ?? undefined }
        return { ...s, attempts: upsertAttempt(s.attempts, attemptN, { validation, outcome: 'blocked' }) }
      }
      const validation = { allowed: true, violations: [], executedSql: data.sql as string | undefined, limitApplied: Boolean(data.limit_applied), ms: ev.elapsed_ms ?? undefined }
      return { ...s, attempts: upsertAttempt(s.attempts, attemptN, { validation }) }
    }
    case 'sql_execution': {
      if (status === 'failed') {
        return { ...s, attempts: upsertAttempt(s.attempts, attemptN, { execution: { ok: false, error: data.error, kind: data.kind, ms: ev.elapsed_ms ?? undefined }, outcome: 'db_error' }) }
      }
      return { ...s, attempts: upsertAttempt(s.attempts, attemptN, { execution: { ok: true, rowCount: data.row_count, ms: ev.elapsed_ms ?? undefined }, outcome: 'ok' }) }
    }
    case 'retry': {
      s = { ...s, retries: Number(data.retry ?? state.retries + 1) }
      // the loop starts over: show generation/validation/execution as pending again until they actually run
      for (const name of ['sql_generation', 'ast_validation', 'sql_execution'] as StepName[]) s = setStep(s, name, { status: 'pending' })
      return s
    }
    case 'complete': {
      const result = data.result as AgentResult
      const failedRun = result.status !== 'success'
      const steps = Object.fromEntries(
        Object.entries(s.steps).map(([k, v]) => [k, v.status === 'pending' || v.status === 'running' ? { ...v, status: 'skipped' as StepStatus } : v]),
      ) as PipelineState['steps']
      return { ...s, steps: { ...steps, complete: { ...steps.complete, status: failedRun ? 'failed' : 'done' } }, phase: 'done', result, finishedAt: now }
    }
    default:
      return s
  }
}

/** Attempts to show in the trace: live ones, or - for a cache hit - the ones recorded when the answer was first produced. */
export function displayAttempts(state: PipelineState): Attempt[] {
  if (state.result && state.cache?.hit) return state.result.attempts.map(fromRecord)
  return state.attempts
}

export function fromRecord(a: AttemptRecord): Attempt {
  const outcome: AttemptOutcome = a.stage === 'ok' ? 'ok' : a.stage === 'execution' ? 'db_error' : a.sql ? 'blocked' : 'no_sql'
  return {
    n: a.attempt, sql: a.sql || undefined, generationMs: a.generation_ms, outcome, recorded: true,
    validation: a.stage === 'guardrail'
      ? { allowed: false, violations: a.violations.map((code) => ({ code, message: '' })), error: a.error ?? undefined, ms: a.validation_ms }
      : { allowed: true, violations: [], executedSql: a.executed_sql ?? undefined, limitApplied: a.limit_applied, ms: a.validation_ms },
    execution: a.stage === 'execution' ? { ok: false, error: a.error ?? undefined, ms: a.execution_ms ?? undefined }
      : a.stage === 'ok' ? { ok: true, rowCount: a.rows ?? undefined, ms: a.execution_ms ?? undefined } : undefined,
  }
}
