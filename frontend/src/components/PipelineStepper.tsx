import { STEP_LABELS, STEP_ORDER, type PipelineState, type StepStatus } from '../lib/pipeline'
import { formatMs } from '../lib/format'
import type { StepName } from '../types'
import { CheckIcon, CircleIcon, MinusIcon, RetryIcon, SpinnerIcon, XIcon } from './Icons'
import { cx } from './ui'

const STATUS_TEXT: Record<StepStatus, string> = { pending: 'waiting', running: 'running', done: 'done', failed: 'failed', skipped: 'skipped' }

function StatusGlyph({ status, retry }: { status: StepStatus; retry?: boolean }) {
  if (status === 'running') return <SpinnerIcon className="animate-spin text-blue-600 dark:text-blue-400" />
  if (status === 'done') return retry ? <RetryIcon className="text-amber-600 dark:text-amber-400" /> : <CheckIcon className="text-emerald-600 dark:text-emerald-400" />
  if (status === 'failed') return <XIcon className="text-red-600 dark:text-red-400" />
  if (status === 'skipped') return <MinusIcon className="text-slate-400" />
  return <CircleIcon className="text-slate-300 dark:text-slate-600" />
}

function detail(name: StepName, state: PipelineState): string | null {
  const s = state.steps[name]
  if (name === 'retry') return state.retries > 0 ? `${state.retries} ${state.retries === 1 ? 'retry' : 'retries'}` : s.status === 'skipped' ? 'not needed' : null
  if (name === 'cache_check' && state.cache) {
    if (state.cache.hit) return state.cache.exact ? 'exact hit' : `${Math.round((state.cache.score ?? 0) * 100)}% match`
    return state.cache.enabled ? 'miss' : 'disabled'
  }
  if (name === 'schema_retrieval' && s.status === 'done') return `${(s.data?.tables as unknown[] | undefined)?.length ?? 0} tables`
  if (name === 'sql_generation' && s.runs > 1) return `attempt ${s.runs}`
  if (s.elapsedMs != null && (s.status === 'done' || s.status === 'failed')) return formatMs(s.elapsedMs)
  return null
}

export function PipelineStepper({ state }: { state: PipelineState }) {
  const current = STEP_ORDER.find((n) => state.steps[n].status === 'running')
  const announce = current ? `${STEP_LABELS[current]}…` : state.phase === 'done' ? 'Finished' : ''
  return (
    <nav aria-label="Pipeline progress" className="w-full">
      <div role="status" aria-live="polite" className="sr-only">{announce}</div>
      <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8">
        {STEP_ORDER.map((name, i) => {
          const s = state.steps[name]
          const retryActive = name === 'retry' && state.retries > 0
          const d = detail(name, state)
          return (
            <li
              key={name}
              data-testid={`step-${name}`}
              data-status={s.status}
              aria-current={s.status === 'running' ? 'step' : undefined}
              className={cx(
                'relative flex min-h-[4.75rem] flex-col justify-between gap-1 rounded-lg border px-3 py-2 text-xs transition-colors',
                s.status === 'running' && 'border-blue-400 bg-blue-50 shadow-sm dark:border-blue-500 dark:bg-blue-950/50',
                s.status === 'done' && !retryActive && 'border-emerald-200 bg-emerald-50/60 dark:border-emerald-900 dark:bg-emerald-950/30',
                retryActive && 'border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950/40',
                s.status === 'failed' && 'border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950/40',
                (s.status === 'pending' || s.status === 'skipped') && 'border-slate-200 bg-white text-slate-500 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-400',
              )}
            >
              <div className="flex items-start gap-1.5 font-medium leading-tight">
                <StatusGlyph status={s.status} retry={retryActive} />
                <span className="mt-px text-slate-500">{i + 1}</span>
                <span className="break-words text-slate-800 dark:text-slate-100">{STEP_LABELS[name]}</span>
              </div>
              <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400">
                <span>{STATUS_TEXT[s.status]}</span>
                {d && <span className="font-medium tabular-nums">{d}</span>}
              </div>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
