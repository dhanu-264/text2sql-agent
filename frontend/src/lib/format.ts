export function formatMs(ms: number | null | undefined): string {
  if (ms == null || Number.isNaN(ms)) return '–'
  if (ms < 1) return '<1 ms'
  if (ms < 10) return `${ms.toFixed(1)} ms`
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`
}

export function formatNumber(n: number, opts: { compact?: boolean; maxFraction?: number } = {}): string {
  if (!Number.isFinite(n)) return '–'
  const { compact = false, maxFraction } = opts
  if (compact && Math.abs(n) >= 10_000) {
    return new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(n)
  }
  return new Intl.NumberFormat('en-US', { maximumFractionDigits: maxFraction ?? (Number.isInteger(n) ? 0 : 2) }).format(n)
}

export function formatPercent(rate: number | null | undefined, digits = 0): string {
  return rate == null ? '–' : `${(rate * 100).toFixed(digits)}%`
}

export function formatUsd(v: number | null | undefined): string {
  if (v == null) return '–'
  return v < 0.01 ? `$${v.toFixed(5)}` : `$${v.toFixed(2)}`
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/
const ISO_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/
export const isIsoDate = (v: unknown): v is string => typeof v === 'string' && (ISO_DATE.test(v) || ISO_DATETIME.test(v))

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** "2026-03-01" -> "Mar 2026" (month starts) else "2026-03-17". Pure string math: no timezone surprises. */
export function formatDateLabel(v: string, monthly: boolean): string {
  const [y, m, d] = v.slice(0, 10).split('-')
  if (!y || !m || !d) return v
  return monthly ? `${MONTHS[Number(m) - 1] ?? m} ${y}` : `${y}-${m}-${d}`
}

export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return '∅'
  if (typeof v === 'number') return formatNumber(v)
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  if (typeof v === 'string') return isIsoDate(v) && v.length > 10 ? v.replace('T', ' ').replace(/\.\d+/, '').replace('+00:00', ' UTC') : v
  return JSON.stringify(v)
}

export function truncate(s: string, n: number): string {
  return s.length <= n ? s : `${s.slice(0, n - 1)}…`
}

export function formatAge(seconds: number | null | undefined): string {
  if (seconds == null) return ''
  if (seconds < 60) return `${Math.round(seconds)}s ago`
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`
  return `${Math.round(seconds / 3600)}h ago`
}
