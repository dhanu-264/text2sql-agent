import { useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { SendIcon, StopIcon } from './Icons'
import { Badge, btnGhost, btnPrimary, cx } from './ui'

const MAX = 500

interface Props {
  running: boolean
  onAsk: (q: string) => void
  onCancel: () => void
  examples: string[]
  demo: boolean
  history: string[]
}

export function QueryForm({ running, onAsk, onCancel, examples, demo, history }: Props) {
  const [text, setText] = useState('')
  const ref = useRef<HTMLTextAreaElement>(null)

  const trimmed = text.trim()
  const valid = trimmed.length >= 3 && trimmed.length <= MAX
  const submit = (e?: FormEvent) => {
    e?.preventDefault()
    if (valid && !running) onAsk(trimmed)
  }
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit() }
  }
  const pick = (q: string) => { setText(q); ref.current?.focus() }

  return (
    <form onSubmit={submit} className="space-y-3" aria-label="Ask a question">
      <label htmlFor="question" className="block text-sm font-semibold text-slate-800 dark:text-slate-100">Ask a business question</label>
      <div className="relative">
        <textarea id="question" ref={ref} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} rows={2} maxLength={MAX}
          placeholder="e.g. What is our monthly paid revenue and how fast is it growing?"
          className="w-full resize-y rounded-xl border border-slate-300 bg-white px-4 py-3 pr-28 text-[15px] leading-relaxed text-slate-900 shadow-sm placeholder:text-slate-400 focus:border-blue-500 focus:outline-2 focus:outline-blue-500/40 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100" />
        <span className={cx('pointer-events-none absolute bottom-2 right-3 text-xs tabular-nums', text.length > MAX - 40 ? 'text-amber-600' : 'text-slate-400')} aria-hidden>{text.length}/{MAX}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {/* Distinct keys matter: without them React reuses one <button> and flips its type, so the click that
            cancels a request can land on a node that has just become type="submit" and re-submit the form. */}
        {running ? (
          <button key="stop" type="button" className={btnGhost} onClick={(e) => { e.preventDefault(); onCancel() }}><StopIcon /> Stop</button>
        ) : (
          <button key="ask" type="submit" className={btnPrimary} disabled={!valid}><SendIcon /> Ask</button>
        )}
        <span className="text-xs text-slate-500">Enter to send · Shift+Enter for a new line</span>
        {demo && <Badge tone="violet" title="LLM_PROVIDER=simulated">demo model: only the example questions are understood</Badge>}
      </div>

      {examples.length > 0 && (
        <div>
          <p className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">Try one</p>
          <ul className="flex flex-wrap gap-2" aria-label="Example questions">
            {examples.map((q) => (
              <li key={q} className="max-w-full">
                <button type="button" onClick={() => pick(q)} title={q}
                  className="max-w-full truncate rounded-full sm:max-w-[22rem] border border-slate-300 bg-white px-3 py-1 text-left text-xs text-slate-700 hover:border-blue-400 hover:bg-blue-50 focus-visible:outline-2 focus-visible:outline-blue-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800">
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {history.length > 0 && (
        <div>
          <p className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">Recent</p>
          <ul className="flex flex-wrap gap-2" aria-label="Recent questions">
            {history.map((q) => (
              <li key={q} className="max-w-full">
                <button type="button" onClick={() => pick(q)} title={q}
                  className="max-w-full truncate rounded-full sm:max-w-[18rem] bg-slate-100 px-3 py-1 text-xs text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700">
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </form>
  )
}
