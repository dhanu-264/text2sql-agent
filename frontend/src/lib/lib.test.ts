import { describe, expect, it } from 'vitest'
import { events } from '../test/fixtures'
import type { AgentResult, ChartSpec, Row } from '../types'
import { MAX_CATEGORIES, needsDualAxis, PIE_MAX_SLICES, prepareChart } from './chartData'
import { csvCell, toCsv } from './csv'
import { formatAge, formatCell, formatDateLabel, formatMs, formatNumber, formatPercent, formatUsd, isIsoDate, truncate } from './format'
import { tokenizeSql } from './sqlHighlight'

describe('formatters', () => {
  it('formatMs picks sensible units', () => {
    expect([0.4, 2.34, 48.6, 999, 1500, 12_340, 61_500].map(formatMs)).toEqual(['<1 ms', '2.3 ms', '49 ms', '999 ms', '1.50 s', '12.3 s', '1m 2s'])
    expect(formatMs(null)).toBe('–')
  })
  it('formatNumber / percent / usd / age / truncate', () => {
    expect(formatNumber(1234567)).toBe('1,234,567')
    expect(formatNumber(12.3456)).toBe('12.35')
    expect(formatNumber(2_500_000, { compact: true })).toBe('2.5M')
    expect(formatNumber(NaN)).toBe('–')
    expect(formatPercent(0.725, 1)).toBe('72.5%')
    expect(formatPercent(null)).toBe('–')
    expect(formatUsd(0.00123)).toBe('$0.00123')
    expect(formatUsd(1.5)).toBe('$1.50')
    expect([30, 600, 7200].map(formatAge)).toEqual(['30s ago', '10m ago', '2h ago'])
    expect(truncate('abcdefghij', 5)).toBe('abcd…')
  })
  it('dates are formatted without timezone shifts', () => {
    expect(formatDateLabel('2026-03-01', true)).toBe('Mar 2026')
    expect(formatDateLabel('2026-03-17', false)).toBe('2026-03-17')
    expect(isIsoDate('2026-03-01')).toBe(true)
    expect(isIsoDate('2026-03-01T10:00:00+00:00')).toBe(true)
    expect(isIsoDate('hello')).toBe(false)
    expect(formatCell(null)).toBe('∅')
    expect(formatCell('2026-03-01T10:00:00.123456+00:00')).toBe('2026-03-01 10:00:00 UTC')
    expect(formatCell(1234.5)).toBe('1,234.5')
    expect(formatCell({ a: 1 })).toBe('{"a":1}')
  })
})

describe('tokenizeSql', () => {
  const join = (sql: string) => tokenizeSql(sql).map((t) => t.text).join('')
  it('is lossless for every SQL statement in the real fixtures', () => {
    for (const name of ['success_first_try', 'recovered_after_retry', 'blocked_all_attempts']) {
      for (const e of events(name)) if (typeof e.data.sql === 'string') expect(join(e.data.sql)).toBe(e.data.sql)
    }
    expect(join("SELECT 'it''s' -- c\nFROM \"Users\" /* x */ WHERE a::int >= 10.5")).toBe("SELECT 'it''s' -- c\nFROM \"Users\" /* x */ WHERE a::int >= 10.5")
  })
  it('classifies the token kinds that matter', () => {
    const kinds = Object.fromEntries(tokenizeSql("SELECT count(*), 'x''y' AS s, 42, \"Id\" FROM t -- note").filter((t) => t.type !== 'space' && t.type !== 'op').map((t) => [t.text, t.type]))
    expect(kinds).toMatchObject({ SELECT: 'keyword', count: 'function', "'x''y'": 'string', 42: 'number', '"Id"': 'ident', FROM: 'keyword', t: 'text', '-- note': 'comment' })
  })
  it('keeps keyword-looking text inside strings and comments as strings/comments', () => {
    const t = tokenizeSql("SELECT 'select from where' /* drop table */")
    expect(t.filter((x) => x.type === 'keyword').map((x) => x.text)).toEqual(['SELECT'])
  })
  it('handles an unterminated string without throwing', () => {
    expect(tokenizeSql("SELECT 'abc").map((t) => t.text).join('')).toBe("SELECT 'abc")
  })
})

describe('csv', () => {
  it('quotes commas, quotes and newlines', () => {
    expect(csvCell('a,b')).toBe('"a,b"')
    expect(csvCell('say "hi"')).toBe('"say ""hi"""')
    expect(csvCell('l1\nl2')).toBe('"l1\nl2"')
    expect(csvCell(null)).toBe('')
    expect(csvCell(12.5)).toBe('12.5')
    expect(csvCell({ a: 1 })).toBe('"{""a"":1}"')
  })
  it('neutralises spreadsheet formula injection in text but leaves real negative numbers alone', () => {
    for (const evil of ['=HYPERLINK("http://x")', '+1+1', '-2+3', '@SUM(A1)', '\tcmd']) expect(csvCell(evil).replace(/^"/, '')).toMatch(/^'/)
    expect(csvCell(-5)).toBe('-5')
  })
  it('builds a CRLF table with a header row', () => {
    const rows: Row[] = [{ a: 1, b: 'x' }, { a: 2, b: null }]
    expect(toCsv(['a', 'b'], rows)).toBe('a,b\r\n1,x\r\n2,\r\n')
  })
})

const spec = (o: Partial<ChartSpec>): ChartSpec => ({ chart_type: 'bar', title: 't', x_key: 'k', y_keys: ['v'], insight: 'i', source: 'llm', ...o })

describe('prepareChart', () => {
  it('table specs and empty results do not chart', () => {
    expect(prepareChart(spec({ chart_type: 'table' }), [{ k: 'a', v: 1 }]).ok).toBe(false)
    expect(prepareChart(spec({}), [])).toMatchObject({ ok: false, reason: 'No rows to plot.' })
    expect(prepareChart(null, [{}]).ok).toBe(false)
  })
  it('rejects specs that point at missing columns instead of rendering a broken chart', () => {
    const r = prepareChart(spec({ y_keys: ['nope'] }), [{ k: 'a', v: 1 }])
    expect(r).toMatchObject({ ok: false }); expect((r as { reason: string }).reason).toContain('nope')
  })
  it('monthly dates become "Mon YYYY" and numeric strings are coerced', () => {
    const r = prepareChart(spec({ chart_type: 'line', x_key: 'month' }), [{ month: '2026-01-01', v: '10' }, { month: '2026-02-01', v: 20.5 }, { month: '2026-03-01', v: null }])
    expect(r.ok && r.chart).toMatchObject({ kind: 'line', temporal: true })
    expect(r.ok && r.chart.data).toEqual([{ month: 'Jan 2026', v: 10 }, { month: 'Feb 2026', v: 20.5 }, { month: 'Mar 2026', v: null }])
  })
  it('non-month-start dates keep the day', () => {
    const r = prepareChart(spec({ chart_type: 'line', x_key: 'd' }), [{ d: '2026-01-15', v: 1 }])
    expect(r.ok && r.chart.data[0]!.d).toBe('2026-01-15')
  })
  it('real chart specs from the backend render as prepared charts', () => {
    for (const name of ['success_first_try', 'recovered_after_retry']) {
      const res = events(name).at(-1)!.data.result as AgentResult
      const r = prepareChart(res.chart, res.rows)
      expect(r.ok, name).toBe(true)
      expect(r.ok && r.chart.data).toHaveLength(res.row_count)
    }
  })
  it('refuses unreadable bar charts with too many categories but allows long line charts', () => {
    const rows = Array.from({ length: MAX_CATEGORIES + 1 }, (_, i) => ({ k: `c${i}`, v: i }))
    expect(prepareChart(spec({}), rows).ok).toBe(false)
    expect(prepareChart(spec({ chart_type: 'line' }), rows).ok).toBe(true)
  })
  it('pie: drops non-positive slices, sorts, and merges the tail into "Other"', () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({ k: `s${i}`, v: i === 3 ? -5 : i + 1 }))
    const r = prepareChart(spec({ chart_type: 'pie' }), rows)
    expect(r.ok).toBe(true)
    if (r.ok) {
      expect(r.chart.groupedOther).toBe(true)
      expect(r.chart.data).toHaveLength(PIE_MAX_SLICES)
      expect(r.chart.data[0]).toEqual({ k: 's11', v: 12 })
      expect(r.chart.data.at(-1)!.k).toBe('Other')
      const total = rows.filter((x) => x.v > 0).reduce((s, x) => s + x.v, 0)
      expect(r.chart.data.reduce((s, p) => s + (p.v as number), 0)).toBe(total)
    }
    expect(prepareChart(spec({ chart_type: 'pie' }), [{ k: 'a', v: -1 }, { k: 'b', v: 0 }]).ok).toBe(false)
  })
})

describe('prepareChart: time series ordering', () => {
  it('sorts a temporal x-axis chronologically even when the SQL returned rows in arbitrary order', () => {
    const rows = [{ k: '2026-03-01', v: 3 }, { k: '2026-01-01', v: 1 }, { k: '2026-12-01', v: 12 }, { k: '2025-11-01', v: 0 }, { k: '2026-02-01', v: 2 }]
    const r = prepareChart(spec({ chart_type: 'line', x_key: 'k' }), rows)
    expect(r.ok && r.chart.data.map((p) => p.k)).toEqual(['Nov 2025', 'Jan 2026', 'Feb 2026', 'Mar 2026', 'Dec 2026'])
    expect(r.ok && r.chart.data.map((p) => p.v)).toEqual([0, 1, 2, 3, 12])    // values travel with their dates
    expect(rows.map((x) => x.k)[0]).toBe('2026-03-01')                       // input is not mutated
  })
  it('keeps the original order for categories (the query asked for it, e.g. ranked)', () => {
    const r = prepareChart(spec({}), [{ k: 'zeta', v: 9 }, { k: 'alpha', v: 1 }, { k: 'mid', v: 5 }])
    expect(r.ok && r.chart.data.map((p) => p.k)).toEqual(['zeta', 'alpha', 'mid'])
  })
  it('dual axis is requested only when two series differ by more than 20x', () => {
    const d = [{ a: 1000, b: 10 }, { a: 800, b: 20 }]
    expect(needsDualAxis(d, ['a', 'b'])).toBe(true)
    expect(needsDualAxis([{ a: 10, b: 20 }], ['a', 'b'])).toBe(false)
    expect(needsDualAxis(d, ['a'])).toBe(false)
    expect(needsDualAxis([{ a: 0, b: 5 }], ['a', 'b'])).toBe(false)
  })
})
