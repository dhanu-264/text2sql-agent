import { useEffect, useState } from 'react'
import { displayAttempts, type PipelineState } from '../lib/pipeline'
import { prepareChart } from '../lib/chartData'
import { ChartView } from './ChartView'
import { DataTable } from './DataTable'
import { RetryTrace } from './RetryTrace'
import { SqlViewer } from './SqlViewer'
import { StatsBadges } from './StatsBadges'
import { Callout, Card, cx } from './ui'

type View = 'chart' | 'table'

export function ResultPanel({ state }: { state: PipelineState }) {
  const result = state.result
  const spec = result?.chart ?? null
  const chartable = result?.status === 'success' && prepareChart(spec, result.rows).ok
  const [view, setView] = useState<View>('chart')
  // New result => start on the chart when there is one, otherwise the table.
  useEffect(() => setView(chartable ? 'chart' : 'table'), [result, chartable])

  if (state.phase === 'error') {
    return <Callout tone="red" title="Could not complete the request" testId="error-card">{state.error}</Callout>
  }
  if (state.phase === 'cancelled') return <Callout tone="amber" title="Cancelled" testId="cancelled-card">The request was stopped before it finished.</Callout>
  if (!result) return null

  const attempts = displayAttempts(state)
  const wall = state.startedAt && state.finishedAt ? state.finishedAt - state.startedAt : null
  const finalAttempt = result.attempts.at(-1)

  return (
    <Card className="space-y-4 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h2 className="text-lg font-semibold leading-snug" data-testid="result-title">{spec?.title ?? result.question}</h2>
        <StatsBadges result={result} wallMs={wall} />
      </div>

      {result.status === 'refused' && (
        <Callout tone="amber" title="The assistant declined this request" testId="refused-card">
          {result.message ?? 'This is not something the analytics database can answer.'}
          <span className="mt-1 block text-xs opacity-80">Nothing was executed against the database.</span>
        </Callout>
      )}
      {result.status === 'failed' && (
        <Callout tone="red" title="No valid query could be produced" testId="failed-card">
          {result.message}
          {attempts.length > 0 && attempts.every((a) => a.outcome === 'blocked') && (
            <span className="mt-1 block text-xs opacity-80">Every attempt was stopped by the SQL guardrail, so nothing ran against the database.</span>
          )}
        </Callout>
      )}

      {result.status === 'success' && (
        <>
          {spec?.insight && (
            <p data-testid="insight" className="rounded-lg border-l-4 border-blue-500 bg-blue-50 px-4 py-3 text-sm leading-relaxed text-slate-800 dark:bg-blue-950/40 dark:text-slate-100">
              {spec.insight}
            </p>
          )}
          <div className="flex items-center gap-1" role="group" aria-label="Result view">
            {(['chart', 'table'] as View[]).map((v) => (
              <button key={v} type="button" aria-pressed={view === v} disabled={v === 'chart' && !chartable} onClick={() => setView(v)}
                title={v === 'chart' && !chartable ? 'This result is best shown as a table' : undefined}
                className={cx('rounded-lg px-3 py-1.5 text-sm font-medium capitalize transition focus-visible:outline-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-40',
                  view === v ? 'bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900' : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800')}>
                {v}
              </button>
            ))}
          </div>
          {view === 'chart' && spec && chartable ? <ChartView spec={spec} rows={result.rows} /> : <DataTable columns={result.columns} rows={result.rows} />}
          {(result.truncated || result.limit_applied) && result.row_count >= 500 && (
            <p className="text-xs text-amber-700 dark:text-amber-400">Showing the first 500 rows (the guardrail caps every query at 500).</p>
          )}
        </>
      )}

      {result.sql && result.status === 'success' && (
        <SqlViewer executedSql={result.sql_pretty ?? result.sql} generatedSql={finalAttempt?.sql} limitApplied={finalAttempt?.limit_applied} />
      )}
      <RetryTrace attempts={attempts} defaultOpen={result.status !== 'success' || result.retries > 0} />
    </Card>
  )
}
