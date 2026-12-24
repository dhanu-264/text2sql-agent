import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { Benchmark } from './components/Benchmark'
import { Header, type Tab } from './components/Header'
import { PipelineStepper } from './components/PipelineStepper'
import { QueryForm } from './components/QueryForm'
import { ResultPanel } from './components/ResultPanel'
import { friendlyError, getExamples, getHealthLenient } from './lib/api'
import { initialState, reducer } from './lib/pipeline'
import { streamQuery } from './lib/sse'
import { useTheme } from './lib/theme'
import type { Examples, Health } from './types'

const HISTORY_KEY = 't2s-history'
const loadHistory = (): string[] => {
  try {
    const v = JSON.parse(localStorage.getItem(HISTORY_KEY) ?? '[]')
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string').slice(0, 6) : []
  } catch { return [] }
}

export default function App() {
  const [theme, toggleTheme] = useTheme()
  const [tab, setTab] = useState<Tab>('ask')
  const [state, dispatch] = useReducer(reducer, initialState)
  const [health, setHealth] = useState<Health | null>(null)
  const [examples, setExamples] = useState<Examples>({ questions: [], demo: false })
  const [history, setHistory] = useState<string[]>(loadHistory)
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    const ac = new AbortController()
    const poll = () => getHealthLenient(ac.signal).then(setHealth).catch(() => undefined)
    poll()
    const id = setInterval(poll, 30_000)
    getExamples(ac.signal).then(setExamples).catch(() => undefined)
    return () => { ac.abort(); clearInterval(id) }
  }, [])

  const remember = (q: string) => setHistory((h) => {
    const next = [q, ...h.filter((x) => x !== q)].slice(0, 6)
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(next)) } catch { /* storage blocked */ }
    return next
  })

  const ask = useCallback(async (question: string) => {
    abortRef.current?.abort()
    const ac = new AbortController()
    abortRef.current = ac
    dispatch({ type: 'start', question })
    remember(question)
    let finished = false
    try {
      await streamQuery(question, {
        signal: ac.signal,
        onEvent: (e) => {
          if (e.type === 'error') { finished = true; dispatch({ type: 'stream_error', message: e.message }) }
          else { if (e.event.step === 'complete') finished = true; dispatch({ type: 'event', event: e.event }) }
        },
      })
      if (!finished && !ac.signal.aborted) dispatch({ type: 'stream_error', message: 'The connection closed before the answer was complete.' })
    } catch (err) {
      if (ac.signal.aborted) dispatch({ type: 'cancelled' })
      else dispatch({ type: 'stream_error', message: friendlyError(err) })
    } finally {
      getHealthLenient().then(setHealth).catch(() => undefined) // refresh the cached-entries counter
    }
  }, [])

  const cancel = useCallback(() => abortRef.current?.abort(), [])
  useEffect(() => () => abortRef.current?.abort(), [])
  const running = state.phase === 'running'

  return (
    <>
      <Header health={health} tab={tab} onTab={setTab} theme={theme} onToggleTheme={toggleTheme} />
      <main className="mx-auto max-w-6xl space-y-6 px-4 py-6">
        {tab === 'benchmark' ? (
          <Benchmark />
        ) : (
          <>
            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
              <QueryForm running={running} onAsk={ask} onCancel={cancel} examples={examples.questions} demo={examples.demo} history={history} />
            </section>
            {state.phase !== 'idle' && (
              <section aria-label="Pipeline" className="space-y-2">
                <div className="flex items-baseline justify-between">
                  <h2 className="text-sm font-semibold text-slate-700 dark:text-slate-200">Pipeline</h2>
                  <p className="max-w-[60%] truncate text-xs text-slate-500" title={state.question}>“{state.question}”</p>
                </div>
                <PipelineStepper state={state} />
              </section>
            )}
            <ResultPanel state={state} />
          </>
        )}
      </main>
      <footer className="mx-auto max-w-6xl px-4 pb-8 text-xs text-slate-500">
        Read-only sandbox · AST-validated SQL · 5 s statement timeout · 500-row cap
      </footer>
    </>
  )
}
