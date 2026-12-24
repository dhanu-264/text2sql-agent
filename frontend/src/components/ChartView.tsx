import { useMemo } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { needsDualAxis, prepareChart } from '../lib/chartData'
import { formatNumber } from '../lib/format'
import type { ChartSpec, Row } from '../types'

const COLORS = Array.from({ length: 8 }, (_, i) => `var(--chart-${i + 1})`)
const tooltipStyle = { background: 'var(--tip-bg)', border: '1px solid var(--tip-border)', color: 'var(--tip-text)', borderRadius: 8, fontSize: 12 }
const compact = (v: unknown) => (typeof v === 'number' ? formatNumber(v, { compact: true }) : String(v ?? ''))
const full = (v: unknown) => (typeof v === 'number' ? formatNumber(v) : String(v ?? ''))
const HEIGHT = 340

export function ChartView({ spec, rows }: { spec: ChartSpec; rows: Row[] }) {
  const prepared = useMemo(() => prepareChart(spec, rows), [spec, rows])
  if (!prepared.ok) return <p className="rounded-lg bg-slate-100 px-4 py-6 text-center text-sm text-slate-600 dark:bg-slate-800 dark:text-slate-300">{prepared.reason}</p>
  const { chart } = prepared
  const dual = needsDualAxis(chart.data, chart.yKeys)
  const margin = { top: 8, right: dual ? 8 : 16, bottom: 8, left: 0 }
  const axis = { tickLine: false, axisLine: { stroke: 'var(--grid)' }, tick: { fontSize: 12 } } as const

  return (
    <figure aria-label={`${spec.chart_type} chart: ${spec.title}`} data-testid="chart" data-chart-type={chart.kind} className="w-full">
      <ResponsiveContainer width="100%" height={HEIGHT}>
        {chart.kind === 'pie' ? (
          <PieChart>
            <Pie data={chart.data} dataKey={chart.yKeys[0]!} nameKey={chart.xKey} innerRadius="45%" outerRadius="80%" paddingAngle={1} isAnimationActive={false}
              label={({ name, percent }: { name?: string; percent?: number }) => `${name} ${((percent ?? 0) * 100).toFixed(0)}%`}>
              {chart.data.map((_, i) => <Cell key={i} fill={COLORS[i % COLORS.length]} />)}
            </Pie>
            <Tooltip contentStyle={tooltipStyle} formatter={(v) => full(v)} />
            <Legend />
          </PieChart>
        ) : chart.kind === 'line' ? (
          <LineChart data={chart.data} margin={margin}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey={chart.xKey} {...axis} minTickGap={24} />
            <YAxis yAxisId="left" {...axis} tickFormatter={compact} width={56} />
            {dual && <YAxis yAxisId="right" orientation="right" {...axis} tickFormatter={compact} width={56} />}
            <Tooltip contentStyle={tooltipStyle} formatter={(v) => full(v)} />
            {chart.yKeys.length > 1 && <Legend />}
            {chart.yKeys.map((k, i) => (
              <Line key={k} yAxisId={dual && i === 1 ? 'right' : 'left'} type="monotone" dataKey={k} stroke={COLORS[i % COLORS.length]} strokeWidth={2.5}
                dot={chart.data.length <= 24} connectNulls={false} isAnimationActive={false} />
            ))}
          </LineChart>
        ) : (
          <BarChart data={chart.data} margin={margin}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey={chart.xKey} {...axis} interval={chart.data.length > 14 ? 'preserveStartEnd' : 0} angle={chart.data.length > 8 ? -30 : 0}
              textAnchor={chart.data.length > 8 ? 'end' : 'middle'} height={chart.data.length > 8 ? 60 : 30} />
            <YAxis yAxisId="left" {...axis} tickFormatter={compact} width={56} />
            {dual && <YAxis yAxisId="right" orientation="right" {...axis} tickFormatter={compact} width={56} />}
            <Tooltip contentStyle={tooltipStyle} formatter={(v) => full(v)} cursor={{ fill: 'var(--grid)', opacity: 0.4 }} />
            {chart.yKeys.length > 1 && <Legend />}
            {chart.yKeys.map((k, i) => (
              <Bar key={k} yAxisId={dual && i === 1 ? 'right' : 'left'} dataKey={k} fill={COLORS[i % COLORS.length]} radius={[4, 4, 0, 0]} isAnimationActive={false} />
            ))}
          </BarChart>
        )}
      </ResponsiveContainer>
      {chart.groupedOther && <figcaption className="mt-1 text-center text-xs text-slate-500">Smaller slices are combined into “Other”.</figcaption>}
    </figure>
  )
}
