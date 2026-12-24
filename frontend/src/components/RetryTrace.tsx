import { useState } from 'react'
import type { Attempt, AttemptOutcome } from '../lib/pipeline'
import { formatMs } from '../lib/format'
import { CodeBlock } from './CodeBlock'
import { ChevronIcon, RetryIcon } from './Icons'
import { Badge, cx } from './ui'

const OUTCOME: Record<AttemptOutcome, { label: string; tone: 'green' | 'red' | 'amber' | 'blue' | 'neutral' }> = {
  ok: { label: 'Executed', tone: 'green' },
  blocked: { label: 'Blocked by guardrail', tone: 'red' },
  db_error: { label: 'Database error', tone: 'red' },
  refused: { label: 'Model declined', tone: 'amber' },
  no_sql: { label: 'No SQL returned', tone: 'amber' },
  running: { label: 'Running…', tone: 'blue' },
}

function AttemptCard({ a, last }: { a: Attempt; last: boolean }) {
  const o = OUTCOME[a.outcome]
  const error = a.execution?.error ?? a.validation?.error
  return (
    <li data-testid={`attempt-${a.n}`} data-outcome={a.outcome} className={cx('rounded-lg border p-3',
      a.outcome === 'ok' ? 'border-emerald-200 dark:border-emerald-900' : a.outcome === 'running' ? 'border-blue-200 dark:border-blue-900' : 'border-slate-200 dark:border-slate-800')}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-semibold">Attempt {a.n}</span>
        <Badge tone={o.tone}>{o.label}</Badge>
        {a.recorded && <Badge tone="neutral" title="Recorded when this answer was first generated">from cache</Badge>}
        <span className="ml-auto text-xs tabular-nums text-slate-500">
          {a.generationMs != null && <>generate {formatMs(a.generationMs)}</>}
          {a.validation?.ms != null && <> · validate {formatMs(a.validation.ms)}</>}
          {a.execution?.ms != null && <> · run {formatMs(a.execution.ms)}</>}
        </span>
      </div>
      {a.refusal && <p className="mt-2 text-sm text-amber-800 dark:text-amber-300">“{a.refusal}”</p>}
      {a.sql && <div className="mt-2"><CodeBlock sql={a.sql} label={`SQL written in attempt ${a.n}`} /></div>}
      {a.validation && !a.validation.allowed && a.validation.violations.length > 0 && (
        <ul className="mt-2 space-y-1" aria-label="Guardrail violations">
          {a.validation.violations.map((v, i) => (
            <li key={i} className="text-xs text-red-800 dark:text-red-300">
              <code className="rounded bg-red-100 px-1 py-0.5 font-mono dark:bg-red-950">{v.code}</code>
              {v.message && <span className="ml-1.5">{v.message}</span>}
            </li>
          ))}
        </ul>
      )}
      {error && a.outcome !== 'blocked' && (
        <p className="mt-2 rounded-md bg-red-50 px-3 py-2 font-mono text-xs text-red-900 dark:bg-red-950/60 dark:text-red-200">{error}</p>
      )}
      {a.outcome === 'ok' && a.execution?.rowCount != null && <p className="mt-2 text-xs text-emerald-700 dark:text-emerald-400">Returned {a.execution.rowCount} rows.</p>}
      {!last && a.outcome !== 'ok' && a.outcome !== 'refused' && (
        <p className="mt-2 flex items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400">
          <RetryIcon /> The exact SQL and error above were sent back to the model for a corrected attempt.
        </p>
      )}
    </li>
  )
}

export function RetryTrace({ attempts, defaultOpen }: { attempts: Attempt[]; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  if (attempts.length === 0) return null
  const retries = Math.max(0, attempts.length - 1)
  return (
    <section aria-label="Self-correction trace" data-testid="retry-trace" className="rounded-xl border border-slate-200 dark:border-slate-800">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-controls="trace-body"
        className="flex w-full items-center gap-2 px-4 py-3 text-left text-sm font-semibold focus-visible:outline-2 focus-visible:outline-blue-600">
        <ChevronIcon className={cx('transition-transform', open ? 'rotate-0' : '-rotate-90')} />
        Self-correction trace
        <span className="font-normal text-slate-500">· {attempts.length} {attempts.length === 1 ? 'attempt' : 'attempts'}</span>
        {retries > 0 && <Badge tone="amber"><RetryIcon width={12} height={12} /> {retries} {retries === 1 ? 'retry' : 'retries'}</Badge>}
      </button>
      {open && (
        <ol id="trace-body" className="space-y-3 px-4 pb-4">
          {attempts.map((a, i) => <AttemptCard key={a.n} a={a} last={i === attempts.length - 1} />)}
        </ol>
      )}
    </section>
  )
}
