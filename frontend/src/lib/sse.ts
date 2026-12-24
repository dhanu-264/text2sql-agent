import type { StepEvent } from '../types'

export interface SseMessage {
  event: string
  data: string
}

/**
 * Incremental Server-Sent-Events parser. Feed it text chunks of ANY size (frames may be split anywhere);
 * it returns the complete messages seen so far. Handles \n, \r\n and \r line endings, `:` comments (keep-alives),
 * multi-line `data:` fields and ignores unknown fields.
 */
export class SseParser {
  private buffer = ''
  private event = ''
  private data: string[] = []

  push(chunk: string): SseMessage[] {
    this.buffer += chunk
    const out: SseMessage[] = []
    // A trailing "\r" might be the first half of "\r\n": keep it for the next chunk.
    const hold = this.buffer.endsWith('\r') ? 1 : 0
    const text = this.buffer.slice(0, this.buffer.length - hold)
    const lines = text.split(/\r\n|\n|\r/)
    this.buffer = lines.pop()! + (hold ? '\r' : '')
    for (const line of lines) {
      if (line === '') {
        if (this.data.length > 0) out.push({ event: this.event || 'message', data: this.data.join('\n') })
        this.event = ''
        this.data = []
      } else if (line.startsWith(':')) {
        continue // comment / keep-alive
      } else {
        const i = line.indexOf(':')
        const field = i === -1 ? line : line.slice(0, i)
        let value = i === -1 ? '' : line.slice(i + 1)
        if (value.startsWith(' ')) value = value.slice(1)
        if (field === 'event') this.event = value
        else if (field === 'data') this.data.push(value)
      }
    }
    return out
  }
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly retryAfter?: number,
    readonly requestId?: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export type StreamEvent =
  | { type: 'step'; event: StepEvent }
  | { type: 'error'; message: string; requestId?: string }

export interface StreamOptions {
  signal?: AbortSignal
  onEvent: (e: StreamEvent) => void
  fetchImpl?: typeof fetch
  baseUrl?: string
}

export async function errorFromResponse(res: Response): Promise<ApiError> {
  let detail = `Request failed (${res.status})`
  let requestId: string | undefined = res.headers.get('x-request-id') ?? undefined
  try {
    const body = (await res.json()) as { detail?: unknown; request_id?: string }
    if (typeof body.detail === 'string') detail = body.detail
    else if (Array.isArray(body.detail) && body.detail[0] && typeof body.detail[0] === 'object') {
      detail = String((body.detail[0] as { msg?: string }).msg ?? detail) // FastAPI validation error
    }
    requestId = body.request_id ?? requestId
  } catch {
    /* non-JSON body (e.g. a proxy error page) */
  }
  const ra = Number(res.headers.get('retry-after'))
  return new ApiError(detail, res.status, Number.isFinite(ra) && ra > 0 ? ra : undefined, requestId)
}

/** POST the question and dispatch each pipeline step as it arrives. Resolves when the stream ends. */
export async function streamQuery(question: string, opts: StreamOptions): Promise<void> {
  const f = opts.fetchImpl ?? fetch
  const res = await f(`${opts.baseUrl ?? ''}/api/query/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({ question }),
    signal: opts.signal,
  })
  if (!res.ok) throw await errorFromResponse(res)
  if (!res.body) throw new ApiError('The server returned an empty response', res.status)

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const parser = new SseParser()
  const handle = (messages: SseMessage[]) => {
    for (const m of messages) {
      let payload: Record<string, unknown>
      try {
        payload = JSON.parse(m.data) as Record<string, unknown>
      } catch {
        continue // ignore a malformed frame rather than killing the whole stream
      }
      if (m.event === 'error') {
        opts.onEvent({ type: 'error', message: String(payload.message ?? 'Unknown error'), requestId: payload.request_id as string | undefined })
      } else {
        opts.onEvent({ type: 'step', event: payload as unknown as StepEvent })
      }
    }
  }
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      handle(parser.push(decoder.decode(value, { stream: true })))
    }
    handle(parser.push(decoder.decode() + '\n\n')) // flush a final unterminated frame
  } finally {
    reader.releaseLock?.()
  }
}
