import { useState } from 'react'
import { CheckIcon, ChevronIcon, CopyIcon } from './Icons'
import { CodeBlock } from './CodeBlock'
import { btnGhost, cx } from './ui'

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand?.('copy') ?? false
    ta.remove()
    return ok
  }
}

interface Props {
  /** SQL that actually ran (guardrail-normalised, LIMIT-capped). */
  executedSql: string
  /** What the model originally wrote, when it differs. */
  generatedSql?: string | null
  limitApplied?: boolean
  defaultOpen?: boolean
}

export function SqlViewer({ executedSql, generatedSql, limitApplied, defaultOpen = false }: Props) {
  const [open, setOpen] = useState(defaultOpen)
  const [showGenerated, setShowGenerated] = useState(false)
  const [copied, setCopied] = useState(false)
  const differs = Boolean(generatedSql && generatedSql.trim() !== executedSql.trim())
  const shown = showGenerated && generatedSql ? generatedSql : executedSql
  const lines = shown.split('\n').length

  const onCopy = async () => {
    if (await copyText(shown)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }

  return (
    <section aria-label="SQL" data-testid="sql-viewer" className="rounded-xl border border-slate-200 dark:border-slate-800">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-controls="sql-body"
          className="flex items-center gap-2 text-sm font-semibold text-slate-800 focus-visible:outline-2 focus-visible:outline-blue-600 dark:text-slate-100">
          <ChevronIcon className={cx('transition-transform', open ? 'rotate-0' : '-rotate-90')} />
          SQL <span className="font-normal text-slate-500">· {lines} {lines === 1 ? 'line' : 'lines'}{limitApplied ? ' · LIMIT enforced' : ''}</span>
        </button>
        <div className="flex gap-2">
          {differs && open && (
            <button type="button" className={cx(btnGhost, 'px-2 py-1 text-xs')} onClick={() => setShowGenerated((g) => !g)} aria-pressed={showGenerated}>
              {showGenerated ? 'Show executed SQL' : 'Show as written by the model'}
            </button>
          )}
          <button type="button" className={cx(btnGhost, 'px-2 py-1 text-xs')} onClick={onCopy} aria-label="Copy SQL">
            {copied ? <><CheckIcon /> Copied</> : <><CopyIcon /> Copy</>}
          </button>
        </div>
      </div>
      <div id="sql-body" className="px-4 pb-4">
        <CodeBlock sql={shown} maxLines={open ? undefined : 3} label={showGenerated ? 'SQL as written by the model' : 'Executed SQL'} />
        {!open && lines > 3 && (
          <button type="button" onClick={() => setOpen(true)} className="mt-1 text-xs font-medium text-blue-700 hover:underline dark:text-blue-400">
            Show all {lines} lines
          </button>
        )}
        {open && differs && !showGenerated && (
          <p className="mt-2 text-xs text-slate-500">Normalised by the AST guardrail: comments stripped, outer LIMIT enforced.</p>
        )}
      </div>
    </section>
  )
}
