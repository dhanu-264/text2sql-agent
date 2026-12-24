import type { Theme } from '../lib/theme'
import type { Health } from '../types'
import { MoonIcon, ShieldIcon, SunIcon } from './Icons'
import { Badge, cx } from './ui'

export type Tab = 'ask' | 'benchmark'

export function Header({ health, tab, onTab, theme, onToggleTheme }: { health: Health | null; tab: Tab; onTab: (t: Tab) => void; theme: Theme; onToggleTheme: () => void }) {
  const dot = health == null ? 'bg-slate-400' : health.status === 'ok' ? 'bg-emerald-500' : health.status === 'degraded' ? 'bg-amber-500' : 'bg-red-500'
  const label = health == null ? 'API unreachable' : health.status === 'ok' ? 'All systems operational' : health.status === 'degraded' ? 'Degraded: cache unavailable' : 'Database unavailable'
  return (
    <header className="border-b border-slate-200 bg-white/80 backdrop-blur dark:border-slate-800 dark:bg-slate-900/80">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
        <div className="flex items-center gap-2.5">
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-blue-600 text-white"><ShieldIcon /></span>
          <div>
            <h1 className="text-base font-bold leading-tight">Analytics Agent</h1>
            <p className="text-xs text-slate-500">Natural language → verified, sandboxed SQL</p>
          </div>
        </div>
        <nav aria-label="Sections" className="flex gap-1">
          {(['ask', 'benchmark'] as Tab[]).map((t) => (
            <button key={t} type="button" onClick={() => onTab(t)} aria-current={tab === t ? 'page' : undefined}
              className={cx('rounded-lg px-3 py-1.5 text-sm font-medium capitalize focus-visible:outline-2 focus-visible:outline-blue-600',
                tab === t ? 'bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900' : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800')}>
              {t === 'ask' ? 'Dashboard' : 'Benchmark'}
            </button>
          ))}
        </nav>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {health?.llm_provider === 'simulated' && <Badge tone="violet" testId="demo-badge" title="Answers come from a deterministic simulated model, not a real LLM">DEMO MODE</Badge>}
          {health && health.llm_provider !== 'simulated' && <Badge title="LLM provider / model">{health.llm_provider}{health.llm_model ? ` · ${health.llm_model}` : ''}</Badge>}
          <span className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300" role="status" data-testid="health" data-status={health?.status ?? 'unreachable'}>
            <span className={cx('h-2 w-2 rounded-full', dot)} aria-hidden /> {label}
            {health?.cache_entries != null && <span className="text-slate-400">· {health.cache_entries} cached</span>}
          </span>
          <button type="button" onClick={onToggleTheme} aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            className="grid h-9 w-9 place-items-center rounded-lg border border-slate-300 text-slate-700 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-blue-600 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800">
            {theme === 'dark' ? <SunIcon /> : <MoonIcon />}
          </button>
        </div>
      </div>
    </header>
  )
}
