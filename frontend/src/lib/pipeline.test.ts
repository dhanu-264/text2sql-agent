import { describe, expect, it } from 'vitest'
import { events } from '../test/fixtures'
import { displayAttempts, initialState, reducer, STEP_ORDER, type PipelineState } from './pipeline'

function play(name: string, upTo?: number): PipelineState {
  let s = reducer(initialState, { type: 'start', question: 'q', now: 1000 })
  const evs = events(name)
  for (const event of evs.slice(0, upTo ?? evs.length)) s = reducer(s, { type: 'event', event, now: 2000 })
  return s
}
const statuses = (s: PipelineState) => Object.fromEntries(STEP_ORDER.map((k) => [k, s.steps[k].status]))

describe('pipeline reducer with real captured streams', () => {
  it('start puts every step in pending and the phase in running', () => {
    const s = reducer(initialState, { type: 'start', question: 'hello' })
    expect(s.phase).toBe('running')
    expect(Object.values(statuses(s)).every((v) => v === 'pending')).toBe(true)
  })

  it('first-try success: all steps done except retry (skipped), final result stored', () => {
    const s = play('success_first_try')
    expect(s.phase).toBe('done')
    expect(statuses(s)).toEqual({ cache_check: 'done', schema_retrieval: 'done', sql_generation: 'done', ast_validation: 'done',
      sql_execution: 'done', retry: 'skipped', chart_spec: 'done', complete: 'done' })
    expect(s.result?.status).toBe('success')
    expect(s.cache).toMatchObject({ hit: false, enabled: true })
    expect(s.attempts).toHaveLength(1)
    expect(s.attempts[0]).toMatchObject({ n: 1, outcome: 'ok' })
    expect(s.attempts[0]!.sql).toMatch(/WITH m AS/i)
    expect(s.attempts[0]!.validation).toMatchObject({ allowed: true, limitApplied: true })
    expect(s.attempts[0]!.execution).toMatchObject({ ok: true, rowCount: 20 })
  })

  it('shows the pipeline progressing: after the first events only early steps have run', () => {
    const early = play('success_first_try', 3) // cache_check started/completed, schema_retrieval started
    expect(early.phase).toBe('running')
    expect(early.steps.cache_check.status).toBe('done')
    expect(early.steps.schema_retrieval.status).toBe('running')
    expect(early.steps.sql_generation.status).toBe('pending')
  })

  it('self-correction: first attempt db_error, retry counted, second attempt ok', () => {
    const s = play('recovered_after_retry')
    expect(s.retries).toBe(1)
    expect(s.attempts.map((a) => a.outcome)).toEqual(['db_error', 'ok'])
    expect(s.attempts[0]!.execution).toMatchObject({ ok: false, kind: 'undefined_column' })
    expect(s.attempts[0]!.execution!.error).toContain('nonexistent_column')
    expect(s.attempts[0]!.sql).toContain('nonexistent_column')
    expect(s.attempts[1]!.sql).not.toContain('nonexistent_column')
    expect(s.steps.retry).toMatchObject({ status: 'done', runs: 0 }) // the retry step has no "started" event
    expect(s.steps.sql_generation.runs).toBe(2)
    expect(s.result?.retries).toBe(1)
  })

  it('a retry resets generation/validation/execution to pending until they run again', () => {
    const evs = events('recovered_after_retry')
    const retryIdx = evs.findIndex((e) => e.step === 'retry')
    const justAfterRetry = play('recovered_after_retry', retryIdx + 1)
    expect(justAfterRetry.steps.retry.status).toBe('done')
    expect(justAfterRetry.steps.sql_generation.status).toBe('pending')
    expect(justAfterRetry.steps.sql_execution.status).toBe('pending')
  })

  it('cache hit: later steps are skipped and the recorded attempts come from the cached result', () => {
    const s = play('cache_hit')
    expect(s.phase).toBe('done')
    expect(s.cache).toMatchObject({ hit: true, exact: true, score: 1 })
    expect(statuses(s)).toMatchObject({ cache_check: 'done', schema_retrieval: 'skipped', sql_generation: 'skipped', chart_spec: 'skipped', complete: 'done' })
    expect(s.attempts).toHaveLength(0)
    const shown = displayAttempts(s)
    expect(shown).toHaveLength(1)
    expect(shown[0]).toMatchObject({ outcome: 'ok', recorded: true })
    expect(s.result?.cache?.hit).toBe(true)
  })

  it('model refusal: result is refused, attempt marked refused, chart step skipped, complete failed', () => {
    const s = play('refused')
    expect(s.result?.status).toBe('refused')
    expect(s.attempts[0]).toMatchObject({ outcome: 'refused' })
    expect(s.attempts[0]!.refusal).toMatch(/not a read-only analytics question/i)
    expect(statuses(s)).toMatchObject({ ast_validation: 'skipped', sql_execution: 'skipped', chart_spec: 'skipped', complete: 'failed' })
  })

  it('guardrail blocks every attempt: 3 retries, 4 blocked attempts with violation codes, run failed', () => {
    const s = play('blocked_all_attempts')
    expect(s.result?.status).toBe('failed')
    expect(s.retries).toBe(3)
    expect(s.attempts).toHaveLength(4)
    expect(s.attempts.every((a) => a.outcome === 'blocked')).toBe(true)
    expect(s.attempts[0]!.validation!.violations.length).toBeGreaterThan(0)
    expect(s.attempts[0]!.validation!.violations[0]!.code).toBe('multiple_statements')
    expect(s.steps.sql_execution.status).toBe('skipped')
    expect(s.steps.complete.status).toBe('failed')
  })

  it('attack blocked once and then refused: blocked attempt followed by a refused one', () => {
    const s = play('refused_after_block')
    expect(s.attempts.map((a) => a.outcome)).toEqual(['blocked', 'refused'])
    expect(s.result?.status).toBe('refused')
    expect(s.retries).toBe(1)
  })

  it('live attempts are mirrored by the recorded attempts in the final result', () => {
    const s = play('recovered_after_retry')
    expect(s.result!.attempts.map((a) => a.stage)).toEqual(['execution', 'ok'])
    expect(s.attempts.map((a) => a.outcome)).toEqual(['db_error', 'ok'])
  })

  it('transport errors fail the running step and keep what had already arrived', () => {
    const s = reducer(play('success_first_try', 5), { type: 'stream_error', message: 'boom', now: 3000 })
    expect(s.phase).toBe('error')
    expect(s.error).toBe('boom')
    expect(Object.values(s.steps).some((x) => x.status === 'failed')).toBe(true)
    expect(s.steps.cache_check.status).toBe('done')
  })

  it('cancelling returns running steps to pending', () => {
    const s = reducer(play('success_first_try', 5), { type: 'cancelled' })
    expect(s.phase).toBe('cancelled')
    expect(Object.values(s.steps).some((x) => x.status === 'running')).toBe(false)
  })

  it('starting a new run discards the previous state', () => {
    const s = reducer(play('success_first_try'), { type: 'start', question: 'next' })
    expect(s).toMatchObject({ phase: 'running', question: 'next', result: null, attempts: [], retries: 0, cache: null, error: null })
  })
})
