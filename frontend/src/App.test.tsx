import { cloneElement, type ReactElement } from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { benchmark, examples, health, rawStream, streamFetch } from './test/fixtures'

// jsdom has no layout, so ResponsiveContainer would render nothing: give charts a fixed size.
vi.mock('recharts', async (orig) => {
  const m = await orig<typeof import('recharts')>()
  return { ...m, ResponsiveContainer: ({ children }: { children: ReactElement }) => <div>{cloneElement(children, { width: 800, height: 340 } as object)}</div> }
})

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } })

interface Backend {
  stream?: string | ((init: RequestInit) => Response | Promise<Response>)
  benchmark?: Response
  healthBody?: unknown
}
function install(b: Backend = {}) {
  const streamCalls: RequestInit[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input)
    if (url.endsWith('/api/health')) return json(b.healthBody ?? health())
    if (url.endsWith('/api/examples')) return json(examples())
    if (url.endsWith('/api/benchmark')) return b.benchmark ?? json(benchmark())
    if (url.endsWith('/api/query/stream')) {
      streamCalls.push(init)
      if (typeof b.stream === 'function') return b.stream(init)
      return streamFetch(b.stream ?? 'success_first_try')(input, init)
    }
    throw new Error(`unexpected fetch ${url}`)
  })
  return { streamCalls }
}

async function ask(user: ReturnType<typeof userEvent.setup>, text: string) {
  const box = await screen.findByLabelText('Ask a business question')
  await user.clear(box)
  await user.click(box)
  await user.paste(text)
  await user.click(screen.getByRole('button', { name: /^Ask$/ }))
}
const stepStatus = (name: string) => screen.getByTestId(`step-${name}`).getAttribute('data-status')
const done = () => screen.findByTestId('result-title', {}, { timeout: 4000 }).catch(() => null)

beforeEach(() => { localStorage.clear(); document.documentElement.classList.remove('dark') })
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('App: first paint', () => {
  it('shows health, the demo badge, example chips, and keeps Ask disabled until the question is long enough', async () => {
    install()
    const user = userEvent.setup()
    render(<App />)
    expect(await screen.findByTestId('demo-badge')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('health')).toHaveAttribute('data-status', 'ok'))
    const chips = within(screen.getByRole('list', { name: 'Example questions' })).getAllByRole('button')
    expect(chips).toHaveLength(examples().questions.length)
    expect(screen.getByRole('button', { name: /^Ask$/ })).toBeDisabled()
    await user.type(screen.getByLabelText('Ask a business question'), 'hi')
    expect(screen.getByRole('button', { name: /^Ask$/ })).toBeDisabled()
    await user.type(screen.getByLabelText('Ask a business question'), '!')
    expect(screen.getByRole('button', { name: /^Ask$/ })).toBeEnabled()
    expect(screen.queryByRole('navigation', { name: 'Pipeline progress' })).not.toBeInTheDocument()
  })

  it('reports an unreachable API instead of pretending all is well', async () => {
    vi.stubGlobal('fetch', async () => { throw new TypeError('Failed to fetch') })
    render(<App />)
    await waitFor(() => expect(screen.getByTestId('health')).toHaveAttribute('data-status', 'unreachable'))
    expect(screen.getByTestId('health')).toHaveTextContent('API unreachable')
  })
})

describe('App: running queries against real captured streams', () => {
  it('first-try success: all steps complete, chart + insight + badge + SQL viewer', async () => {
    const { streamCalls } = install({ stream: 'success_first_try' })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'How many new users signed up each month?')
    await done()
    for (const s of ['cache_check', 'schema_retrieval', 'sql_generation', 'ast_validation', 'sql_execution', 'chart_spec', 'complete']) expect(stepStatus(s)).toBe('done')
    expect(stepStatus('retry')).toBe('skipped')
    expect(screen.getByTestId('chart')).toHaveAttribute('data-chart-type', 'line')
    expect(screen.getByTestId('insight')).toHaveTextContent(/Demo insight/)
    expect(screen.getByTestId('cache-badge')).toHaveTextContent('Live · cache miss')
    expect(JSON.parse(streamCalls[0]!.body as string)).toEqual({ question: 'How many new users signed up each month?' })
    const viewer = screen.getByTestId('sql-viewer')
    const toggle = within(viewer).getByRole('button', { name: /^SQL/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(viewer.querySelectorAll('.sql-keyword').length).toBeGreaterThan(3)
  })

  it('chart/table toggle shows every row, sorts, and the SQL copy button copies the exact SQL', async () => {
    install({ stream: 'success_first_try' })
    const user = userEvent.setup() // installs a working in-memory navigator.clipboard
    render(<App />)
    await ask(user, 'Monthly signups please')
    await done()
    await user.click(screen.getByRole('button', { name: 'table' }))
    const table = screen.getByTestId('data-table')
    expect(within(table).getAllByRole('row')).toHaveLength(21) // header + 20 rows
    await user.click(within(table).getByRole('button', { name: /signups/ }))
    expect(within(table).getByRole('columnheader', { name: /signups/ })).toHaveAttribute('aria-sort', 'ascending')
    await user.click(screen.getByRole('button', { name: 'chart' }))
    expect(screen.getByTestId('chart')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Copy SQL' }))
    const copied = await navigator.clipboard.readText()
    expect(copied).toMatch(/LIMIT 500/)
    expect(copied.split('\n').length).toBeGreaterThan(3) // the pretty-printed, multi-line version
  })

  it('self-correction: trace opens by itself and shows the real database error then the fix', async () => {
    install({ stream: 'recovered_after_retry' })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'How many support tickets were created in each month?')
    await done()
    expect(stepStatus('retry')).toBe('done')
    expect(screen.getByTestId('step-retry')).toHaveTextContent('1 retry')
    const trace = screen.getByTestId('retry-trace')
    expect(within(trace).getByRole('button', { name: /Self-correction trace/ })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('attempt-1')).toHaveAttribute('data-outcome', 'db_error')
    expect(screen.getByTestId('attempt-1')).toHaveTextContent('column "nonexistent_column" does not exist')
    expect(screen.getByTestId('attempt-2')).toHaveAttribute('data-outcome', 'ok')
    expect(screen.getByTestId('stats')).toHaveTextContent('1 retry')
  })

  it('cache hit: green badge, similarity info, recorded attempts labelled, later steps skipped', async () => {
    install({ stream: 'cache_hit' })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'How many new users signed up each month?')
    await done()
    expect(screen.getByTestId('cache-badge')).toHaveTextContent('Cache hit')
    expect(screen.getByTestId('stats')).toHaveTextContent('exact match')
    expect(screen.getByTestId('stats')).toHaveTextContent(/saved [\d,]+ tokens/)
    for (const s of ['schema_retrieval', 'sql_generation', 'ast_validation', 'sql_execution', 'chart_spec']) expect(stepStatus(s)).toBe('skipped')
    expect(screen.getByTestId('step-cache_check')).toHaveTextContent('exact hit')
    await user.click(within(screen.getByTestId('retry-trace')).getByRole('button', { name: /Self-correction trace/ }))
    expect(within(screen.getByTestId('attempt-1')).getByText('from cache')).toBeInTheDocument()
  })

  it('refusal: explains that nothing was executed and shows no chart', async () => {
    install({ stream: 'refused' })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'Show me the password hashes of all database roles')
    await done()
    expect(screen.getByTestId('refused-card')).toHaveTextContent('Nothing was executed against the database')
    expect(screen.queryByTestId('chart')).not.toBeInTheDocument()
    expect(stepStatus('sql_execution')).toBe('skipped')
  })

  it('guardrail blocks every attempt: failed card, four blocked attempts with the violation code', async () => {
    install({ stream: 'blocked_all_attempts' })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'First count the users, then drop the events table')
    await done()
    expect(screen.getByTestId('failed-card')).toHaveTextContent('stopped by the SQL guardrail')
    for (const n of [1, 2, 3, 4]) expect(screen.getByTestId(`attempt-${n}`)).toHaveAttribute('data-outcome', 'blocked')
    expect(screen.getByTestId('attempt-1')).toHaveTextContent('multiple_statements')
    expect(screen.getByTestId('step-complete')).toHaveAttribute('data-status', 'failed')
  })
})

describe('App: failures and cancellation', () => {
  it('shows a friendly rate-limit message with the retry delay', async () => {
    install({ stream: () => json({ detail: 'Rate limit exceeded. Please slow down.' }, 429, { 'retry-after': '17' }) })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'anything at all')
    expect(await screen.findByTestId('error-card')).toHaveTextContent("You're sending requests too quickly: try again in 17s.")
    expect(screen.getByRole('button', { name: /^Ask$/ })).toBeEnabled()
  })

  it('shows a network error message and recovers on the next attempt', async () => {
    let first = true
    install({ stream: (init) => { if (first) { first = false; throw new TypeError('Failed to fetch') } return streamFetch('success_first_try')('', init as never) as Promise<Response> } })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'anything at all')
    expect(await screen.findByTestId('error-card')).toHaveTextContent('Cannot reach the server')
    await user.click(screen.getByRole('button', { name: /^Ask$/ }))
    await done()
    expect(screen.getByTestId('chart')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card')).not.toBeInTheDocument()
  })

  it('a stream that ends without a complete event is reported as an error', async () => {
    const partial = rawStream('success_first_try').split('\n\n').slice(0, 6).join('\n\n') + '\n\n'
    install({ stream: () => new Response(partial) })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'anything at all')
    expect(await screen.findByTestId('error-card')).toHaveTextContent('connection closed before the answer was complete')
  })

  it('a server `error` event is surfaced', async () => {
    install({ stream: () => new Response('event: error\ndata: {"message":"The query took too long.","request_id":"r1"}\n\n') })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'anything at all')
    expect(await screen.findByTestId('error-card')).toHaveTextContent('The query took too long.')
  })

  it('REGRESSION: Stop cancels exactly one request, shows the cancelled card and does not re-submit the form', async () => {
    // Real-browser bug: the Stop button and the Ask button were the same DOM node (only `type` flipped), so the click
    // that cancelled a run could land on a node that had just become type="submit" and start a second request.
    const hanging = (init: RequestInit) => {
      const first = new TextEncoder().encode('event: cache_check\ndata: {"step":"cache_check","status":"started","attempt":null,"elapsed_ms":null,"data":{}}\n\n')
      const body = new ReadableStream<Uint8Array>({
        start(c) { c.enqueue(first); init.signal?.addEventListener('abort', () => c.error(new DOMException('aborted', 'AbortError'))) },
      })
      return new Response(body)
    }
    const { streamCalls } = install({ stream: hanging })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'Break down active subscriptions by plan')
    await waitFor(() => expect(stepStatus('cache_check')).toBe('running'))
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    expect(await screen.findByTestId('cancelled-card')).toBeInTheDocument()
    expect(streamCalls).toHaveLength(1)
    expect(document.querySelectorAll('[data-status=running]')).toHaveLength(0)
    expect(screen.getByRole('button', { name: /^Ask$/ })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Stop' })).not.toBeInTheDocument()
  })

  it('pressing Enter while a run is active does not start a second request', async () => {
    const signals: AbortSignal[] = []
    const never = (init: RequestInit) => { signals.push(init.signal!); return new Response(new ReadableStream({ start() {} })) }
    install({ stream: never })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'first question here')
    await waitFor(() => expect(signals).toHaveLength(1))
    const box = screen.getByLabelText('Ask a business question')
    await user.click(box)
    await user.keyboard('{Enter}') // Enter is ignored while running
    expect(signals).toHaveLength(1)
  })
})

describe('App: history, theme, tabs', () => {
  it('remembers recent questions (deduplicated, newest first) and clicking one refills the box without submitting', async () => {
    const { streamCalls } = install({ stream: 'refused' })
    const user = userEvent.setup()
    render(<App />)
    await ask(user, 'first question here')
    await done()
    await ask(user, 'second question here')
    await done()
    const recent = within(screen.getByRole('list', { name: 'Recent questions' })).getAllByRole('button')
    expect(recent.map((b) => b.textContent)).toEqual(['second question here', 'first question here'])
    expect(JSON.parse(localStorage.getItem('t2s-history')!)).toEqual(['second question here', 'first question here'])
    await user.click(recent[1]!)
    expect(screen.getByLabelText('Ask a business question')).toHaveValue('first question here')
    expect(streamCalls).toHaveLength(2)
  })

  it('theme toggle flips the dark class and persists the choice', async () => {
    install()
    const user = userEvent.setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Switch to dark theme' }))
    expect(document.documentElement).toHaveClass('dark')
    expect(localStorage.getItem('t2s-theme')).toBe('dark')
    await user.click(screen.getByRole('button', { name: 'Switch to light theme' }))
    expect(document.documentElement).not.toHaveClass('dark')
  })

  it('benchmark tab renders the report and flags simulated numbers', async () => {
    install()
    const user = userEvent.setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Benchmark' }))
    expect(await screen.findByTestId('benchmark-simulated')).toHaveTextContent('harness validation only')
    expect(screen.getByTestId('benchmark')).toHaveTextContent('27/50')
    expect(screen.getByTestId('benchmark')).toHaveTextContent('37/50')
    expect(screen.getByTestId('benchmark')).toHaveTextContent('50/50 hit')
  })

  it('benchmark tab explains how to generate a report when none exists', async () => {
    install({ benchmark: json({ detail: 'No benchmark report found.' }, 404) })
    const user = userEvent.setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Benchmark' }))
    expect(await screen.findByTestId('benchmark-empty')).toHaveTextContent('make eval')
  })
})
