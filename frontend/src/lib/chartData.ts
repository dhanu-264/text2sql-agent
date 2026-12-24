import type { ChartSpec, Row } from '../types'
import { formatDateLabel, isIsoDate, truncate } from './format'

export interface ChartPoint {
  [key: string]: string | number | null
}
export interface PreparedChart {
  kind: 'bar' | 'line' | 'pie'
  data: ChartPoint[]
  xKey: string
  yKeys: string[]
  temporal: boolean
  /** pie only: slices beyond the limit are merged into "Other" */
  groupedOther: boolean
}
export type ChartCheck = { ok: true; chart: PreparedChart } | { ok: false; reason: string }

export const MAX_CATEGORIES = 40
export const PIE_MAX_SLICES = 8

const toNumber = (v: unknown): number | null => {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v)
  return null
}

/** Turn the agent's chart spec + rows into Recharts-ready data, or explain why a chart can't be drawn. */
export function prepareChart(spec: ChartSpec | null, rows: Row[]): ChartCheck {
  if (!spec || spec.chart_type === 'table') return { ok: false, reason: 'This result is best read as a table.' }
  if (rows.length === 0) return { ok: false, reason: 'No rows to plot.' }
  const { x_key: xKey, y_keys: yKeys } = spec
  if (!xKey || yKeys.length === 0) return { ok: false, reason: 'The chart specification is incomplete.' }
  const first = rows[0] ?? {}
  const missing = [xKey, ...yKeys].filter((k) => !(k in first))
  if (missing.length) return { ok: false, reason: `Chart columns not found in the result: ${missing.join(', ')}.` }
  if (spec.chart_type !== 'line' && rows.length > MAX_CATEGORIES) {
    return { ok: false, reason: `Too many categories (${rows.length}) for a readable ${spec.chart_type} chart; showing the table.` }
  }

  const temporal = rows.every((r) => isIsoDate(r[xKey]))
  const monthly = temporal && rows.every((r) => String(r[xKey]).slice(8, 10) === '01')
  // SQL without ORDER BY returns months in arbitrary order; ISO dates sort chronologically as plain strings.
  const ordered = temporal ? [...rows].sort((a, b) => String(a[xKey]).localeCompare(String(b[xKey]))) : rows
  let data: ChartPoint[] = ordered.map((r) => {
    const raw = r[xKey]
    const label = temporal ? formatDateLabel(String(raw), monthly) : raw == null ? '(none)' : truncate(String(raw), 24)
    const point: ChartPoint = { [xKey]: label }
    for (const y of yKeys) point[y] = toNumber(r[y])
    return point
  })

  if (spec.chart_type === 'pie') {
    const y = yKeys[0]!
    let slices = data.filter((p) => (p[y] as number | null) != null && (p[y] as number) > 0).sort((a, b) => (b[y] as number) - (a[y] as number))
    if (slices.length === 0) return { ok: false, reason: 'A pie chart needs positive values.' }
    let groupedOther = false
    if (slices.length > PIE_MAX_SLICES) {
      const rest = slices.slice(PIE_MAX_SLICES - 1)
      slices = [...slices.slice(0, PIE_MAX_SLICES - 1), { [xKey]: 'Other', [y]: rest.reduce((s, p) => s + (p[y] as number), 0) }]
      groupedOther = true
    }
    return { ok: true, chart: { kind: 'pie', data: slices, xKey, yKeys: [y], temporal: false, groupedOther } }
  }
  if (!temporal && spec.chart_type === 'line') data = data.slice() // category line charts keep result order
  return { ok: true, chart: { kind: spec.chart_type, data, xKey, yKeys, temporal, groupedOther: false } }
}

/** Two series with wildly different magnitudes (e.g. users vs. a percentage) are unreadable on one axis. */
export function needsDualAxis(data: ChartPoint[], yKeys: string[]): boolean {
  if (yKeys.length !== 2) return false
  const peak = (k: string) => Math.max(0, ...data.map((p) => Math.abs((p[k] as number | null) ?? 0)))
  const [a, b] = [peak(yKeys[0]!), peak(yKeys[1]!)]
  if (a === 0 || b === 0) return false
  return Math.max(a, b) / Math.min(a, b) > 20
}
