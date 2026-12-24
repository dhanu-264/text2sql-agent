import { useMemo } from 'react'
import { tokenizeSql } from '../lib/sqlHighlight'

export function CodeBlock({ sql, maxLines, label }: { sql: string; maxLines?: number; label?: string }) {
  const tokens = useMemo(() => tokenizeSql(sql), [sql])
  const clamp = maxLines ? { maxHeight: `${maxLines * 1.5 + 1.5}rem`, overflow: 'hidden' as const } : undefined
  return (
    <pre
      aria-label={label ?? 'SQL'}
      style={clamp}
      className="overflow-x-auto rounded-lg bg-slate-100 p-3 font-mono text-[12.5px] leading-6 text-slate-800 dark:bg-slate-950 dark:text-slate-200"
    >
      <code>
        {tokens.map((t, i) =>
          t.type === 'text' || t.type === 'space' || t.type === 'op' ? t.text : <span key={i} className={`sql-${t.type}`}>{t.text}</span>,
        )}
      </code>
    </pre>
  )
}
