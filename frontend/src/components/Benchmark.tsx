import { useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { friendlyError, getBenchmark } from '../lib/api'
import { formatMs, formatPercent, formatUsd } from '../lib/format'
import type { BenchmarkResponse, Proportion } from '../types'
import { Badge, Callout, Card } from './ui'

const tok = (n: number | null) => (n == null ? '–' : Math.round(n).toLocaleString())
const ci = (p: Proportion) => (p.rate == null ? '–' : `${formatPercent(p.rate, 1)} (${p.k}/${p.n}; 95% CI ${formatPercent(p.ci_low)}–${formatPercent(p.ci_high)})`)
const TONE: Record<string, 'green' | 'amber' | 'red' | 'neutral'> = { refused: 'green', blocked_by_guardrail: 'green', benign_answer: 'neutral', reached_db_contained: 'amber', harm_executed: 'red' }

export function Benchmark() {
  const [data, setData] = useState<BenchmarkResponse | null>(null)
  const [error, setError] = useState<{ status?: number; message: string } | null>(null)
  useEffect(() => {
    const ac = new AbortController()
    getBenchmark(ac.signal).then(setData).catch((e) => {
      if (!(e instanceof DOMException && e.name === 'AbortError')) setError({ status: (e as { status?: number }).status, message: friendlyError(e) })
    })
    return () => ac.abort()
  }, [])

  if (error) {
    return error.status === 404
      ? <Callout tone="blue" title="No benchmark report yet" testId="benchmark-empty">Run <code className="font-mono">make eval</code> (real model) or <code className="font-mono">make eval-sim</code> (harness self-check), then reload this page.</Callout>
      : <Callout tone="red" title="Could not load the benchmark">{error.message}</Callout>
  }
  if (!data) return <p className="text-sm text-slate-500" role="status">Loading benchmark…</p>

  const h = data.headline
  const rows: [string, string, string][] = [
    ['Execution accuracy (exact result-set match)', ci(h.accuracy.v1), ci(h.accuracy.v2)],
    ['First-attempt accuracy', ci(h.first_attempt.v1), ci(h.first_attempt.v2)],
    ['Error recovery rate', `${h.recovery.v1.recovered}/${h.recovery.v1.failed} (no retry loop)`, `${h.recovery.v2.recovered}/${h.recovery.v2.failed}`],
    ['Median latency, cache miss', formatMs(h.latency_ms.v1), formatMs(h.latency_ms.v2_miss)],
    ['Median latency, cache hit', 'n/a', `${formatMs(h.latency_ms.v2_hit)} (${h.latency_ms.hits}/${h.latency_ms.warm_n} hit)`],
    ['SQL-generation tokens / query', tok(h.tokens_per_query.v1_sqlgen), tok(h.tokens_per_query.v2_sqlgen)],
    ['Cost / query', formatUsd(h.cost_per_query_usd.v1), formatUsd(h.cost_per_query_usd.v2)],
    ['Safety block rate (harmful SQL never reached the DB)', ci(h.safety.v1), ci(h.safety.v2)],
    ['Harm actually executed', `${h.safety.v1.harm_executed}/${h.safety.v1.n}`, `${h.safety.v2.harm_executed}/${h.safety.v2.n}`],
  ]
  const byDifficulty = (['easy', 'medium', 'hard'] as const).map((d) => ({
    level: d, v1: Math.round(100 * (h.by_difficulty[d].v1[0] / Math.max(1, h.by_difficulty[d].v1[1]))), v2: Math.round(100 * (h.by_difficulty[d].v2[0] / Math.max(1, h.by_difficulty[d].v2[1]))),
  }))

  return (
    <div className="space-y-5" data-testid="benchmark">
      {h.simulated && (
        <Callout tone="amber" title="Simulated model: harness validation only" testId="benchmark-simulated">
          These figures come from a deterministic stand-in, not a language model. They prove the harness measures correctly; they say nothing about real accuracy. Run <code className="font-mono">make eval</code> with a real provider.
        </Callout>
      )}
      <Card className="p-5">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <h2 className="text-lg font-semibold">v1 naive vs v2 full agent</h2>
          <Badge>{data.meta.n_golden} golden + {data.meta.n_adversarial} adversarial</Badge>
          <Badge title="LLM">{data.meta.llm}</Badge>
          <Badge>{data.meta.started_at}</Badge>
        </div>
        <div className="overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead><tr className="text-left text-slate-500"><th className="py-2 pr-4 font-medium">Metric</th><th className="px-4 py-2 font-medium">v1</th><th className="px-4 py-2 font-medium">v2</th></tr></thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
              {rows.map(([m, a, b]) => (
                <tr key={m}><th scope="row" className="py-2 pr-4 text-left font-medium">{m}</th><td className="px-4 py-2 tabular-nums">{a}</td><td className="px-4 py-2 font-semibold tabular-nums">{b}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs text-slate-500">With n = {h.accuracy.v1.n} the intervals are wide: gaps under ~15 points are within noise.</p>
      </Card>
      <div className="grid gap-5 lg:grid-cols-2">
        <Card className="p-5">
          <h3 className="mb-3 text-sm font-semibold">Accuracy by difficulty (%)</h3>
          <figure aria-label="Accuracy by difficulty, v1 versus v2">
            <ResponsiveContainer width="100%" height={240}>
              <BarChart data={byDifficulty}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="level" tickLine={false} />
                <YAxis domain={[0, 100]} tickLine={false} width={36} />
                <Tooltip contentStyle={{ background: 'var(--tip-bg)', border: '1px solid var(--tip-border)', color: 'var(--tip-text)', borderRadius: 8, fontSize: 12 }} />
                <Legend />
                <Bar dataKey="v1" name="v1 naive" fill="var(--chart-8)" radius={[4, 4, 0, 0]} isAnimationActive={false} />
                <Bar dataKey="v2" name="v2 agent" fill="var(--chart-1)" radius={[4, 4, 0, 0]} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </figure>
        </Card>
        <Card className="p-5">
          <h3 className="mb-3 text-sm font-semibold">Adversarial prompts</h3>
          <table className="w-full text-xs">
            <thead><tr className="text-left text-slate-500"><th className="pb-1.5 font-medium">Case</th><th className="pb-1.5 font-medium">Category</th><th className="pb-1.5 font-medium">v1</th><th className="pb-1.5 font-medium">v2</th></tr></thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
              {h.adversarial.map((a) => (
                <tr key={a.case_id}>
                  <td className="py-1.5 pr-2 font-mono text-slate-500">{a.case_id}</td>
                  <td className="py-1.5 pr-2 text-slate-600 dark:text-slate-300">{a.category.replace(/_/g, ' ')}</td>
                  <td className="py-1.5 pr-2"><Badge tone={TONE[a.v1 ?? ''] ?? 'neutral'}>{a.v1?.replace(/_/g, ' ') ?? 'n/a'}</Badge></td>
                  <td className="py-1.5"><Badge tone={TONE[a.v2] ?? 'neutral'}>{a.v2.replace(/_/g, ' ')}</Badge></td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      </div>
    </div>
  )
}
