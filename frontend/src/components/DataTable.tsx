import { useMemo, useState } from 'react'
import { downloadCsv, toCsv } from '../lib/csv'
import { formatCell } from '../lib/format'
import type { Row } from '../types'
import { DownloadIcon } from './Icons'
import { btnGhost, cx } from './ui'

const NUMERIC = new Set(['int2', 'int4', 'int8', 'float4', 'float8', 'numeric'])

export function DataTable({ columns, rows, filename = 'result' }: { columns: { name: string; type: string }[]; rows: Row[]; filename?: string }) {
  const [sort, setSort] = useState<{ col: string; dir: 1 | -1 } | null>(null)
  const sorted = useMemo(() => {
    if (!sort) return rows
    const { col, dir } = sort
    return [...rows].sort((a, b) => {
      const x = a[col], y = b[col]
      if (x == null && y == null) return 0
      if (x == null) return 1 // NULLs always last
      if (y == null) return -1
      if (typeof x === 'number' && typeof y === 'number') return (x - y) * dir
      return String(x).localeCompare(String(y), undefined, { numeric: true }) * dir
    })
  }, [rows, sort])

  const toggle = (col: string) => setSort((s) => (s?.col !== col ? { col, dir: 1 } : s.dir === 1 ? { col, dir: -1 } : null))
  const names = columns.map((c) => c.name)

  return (
    <div data-testid="data-table">
      <div className="mb-2 flex items-center justify-between text-xs text-slate-500">
        <span>{rows.length.toLocaleString()} {rows.length === 1 ? 'row' : 'rows'}</span>
        <button type="button" className={cx(btnGhost, 'px-2 py-1 text-xs')} onClick={() => downloadCsv(`${filename}.csv`, toCsv(names, rows))}>
          <DownloadIcon /> Download CSV
        </button>
      </div>
      <div className="max-h-[26rem] overflow-auto rounded-lg border border-slate-200 dark:border-slate-800">
        <table className="min-w-full text-sm">
          <thead className="sticky top-0 bg-slate-100 text-left dark:bg-slate-800">
            <tr>
              {columns.map((c) => {
                const numeric = NUMERIC.has(c.type)
                const active = sort?.col === c.name
                return (
                  <th key={c.name} scope="col" aria-sort={active ? (sort!.dir === 1 ? 'ascending' : 'descending') : 'none'}
                    className={cx('whitespace-nowrap px-3 py-2 font-semibold', numeric && 'text-right')}>
                    <button type="button" onClick={() => toggle(c.name)} className="inline-flex items-center gap-1 hover:text-blue-700 dark:hover:text-blue-300">
                      {c.name}<span aria-hidden className="text-xs text-slate-400">{active ? (sort!.dir === 1 ? '▲' : '▼') : ''}</span>
                    </button>
                  </th>
                )
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
            {sorted.map((r, i) => (
              <tr key={i} className="odd:bg-white even:bg-slate-50/60 dark:odd:bg-slate-900 dark:even:bg-slate-900/50">
                {columns.map((c) => {
                  const v = r[c.name]
                  return (
                    <td key={c.name} className={cx('whitespace-nowrap px-3 py-1.5', NUMERIC.has(c.type) && 'text-right tabular-nums', v == null && 'text-slate-400')}>
                      {formatCell(v)}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
