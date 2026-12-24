import { describe, expect, it, vi } from 'vitest'
import { events, rawStream, streamFetch } from '../test/fixtures'
import { ApiError, SseParser, streamQuery, type StreamEvent } from './sse'

const collect = (text: string, split: number[] = []): { event: string; data: string }[] => {
  const p = new SseParser()
  const out: { event: string; data: string }[] = []
  let last = 0
  for (const cut of [...split, text.length]) {
    out.push(...p.push(text.slice(last, cut)))
    last = cut
  }
  return out
}

describe('SseParser', () => {
  it('parses named events, keep-alive comments and multi-line data', () => {
    const text = ': stream-open\n\nevent: a\ndata: {"x":1}\n\n: keepalive\n\nevent: b\ndata: line1\ndata: line2\n\n'
    expect(collect(text)).toEqual([{ event: 'a', data: '{"x":1}' }, { event: 'b', data: 'line1\nline2' }])
  })

  it('defaults the event name and ignores unknown fields, ids and retry hints', () => {
    expect(collect('id: 7\nretry: 100\ndata: hi\n\n')).toEqual([{ event: 'message', data: 'hi' }])
  })

  it.each([['\r\n'], ['\r'], ['\n']])('handles %j line endings', (eol) => {
    const text = ['event: a', 'data: 1', '', 'event: b', 'data: 2', '', ''].join(eol)
    // A trailing bare "\r" is held back (it may be half of "\r\n"); streamQuery's end-of-stream flush releases it.
    const tail = eol === '\r' ? '\n' : ''
    expect(collect(text + tail).map((m) => m.event)).toEqual(['a', 'b'])
    if (eol === '\r') expect(collect(text).map((m) => m.event)).toEqual(['a'])
  })

  it('a CRLF split between chunks does not produce a phantom empty line', () => {
    const text = 'event: a\r\ndata: 1\r\n\r\nevent: b\r\ndata: 2\r\n\r\n'
    for (let cut = 1; cut < text.length; cut++) expect(collect(text, [cut]).map((m) => m.event), `cut at ${cut}`).toEqual(['a', 'b'])
  })

  it('yields identical messages no matter where the stream is split (every 1- and 2-way split of a real stream)', () => {
    const text = rawStream('recovered_after_retry')
    const whole = collect(text)
    expect(whole.length).toBeGreaterThan(15)
    for (let a = 1; a < text.length; a += 37) {
      expect(collect(text, [a])).toEqual(whole)
      for (let b = a + 1; b < text.length; b += 211) expect(collect(text, [a, b])).toEqual(whole)
    }
    for (let i = 1; i < 200; i++) expect(collect(text.slice(0, 600), [i])).toEqual(collect(text.slice(0, 600)))
  })

  it('does not emit an unterminated frame until its blank line arrives', () => {
    const p = new SseParser()
    expect(p.push('event: a\ndata: {"x"')).toEqual([])
    expect(p.push(':1}\n')).toEqual([])
    expect(p.push('\n')).toEqual([{ event: 'a', data: '{"x":1}' }])
  })
})

describe('streamQuery', () => {
  async function run(fixture: string, chunk?: number): Promise<StreamEvent[]> {
    const got: StreamEvent[] = []
    await streamQuery('q', { fetchImpl: streamFetch(fixture, chunk), onEvent: (e) => got.push(e) })
    return got
  }

  it('delivers every step event of a real stream, in order, regardless of chunking', async () => {
    const expected = events('recovered_after_retry')
    for (const chunk of [1, 7, 97, 1024, 1_000_000]) {
      const got = await run('recovered_after_retry', chunk)
      expect(got.every((e) => e.type === 'step')).toBe(true)
      expect(got.map((e) => (e.type === 'step' ? `${e.event.step}:${e.event.status}` : ''))).toEqual(expected.map((e) => `${e.step}:${e.status}`))
    }
  })

  it('posts JSON with the question and an event-stream Accept header', async () => {
    const f = vi.fn(streamFetch('refused'))
    await streamQuery('Show me pg_shadow', { fetchImpl: f as typeof fetch, onEvent: () => {}, baseUrl: 'http://api.test' })
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('http://api.test/api/query/stream')
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body as string)).toEqual({ question: 'Show me pg_shadow' })
    expect((init.headers as Record<string, string>).Accept).toBe('text/event-stream')
  })

  it('maps an `error` event to a typed error callback', async () => {
    const body = 'event: error\ndata: {"message":"The query took too long.","request_id":"abc"}\n\n'
    const f = (async () => new Response(body, { status: 200 })) as typeof fetch
    const got: StreamEvent[] = []
    await streamQuery('q', { fetchImpl: f, onEvent: (e) => got.push(e) })
    expect(got).toEqual([{ type: 'error', message: 'The query took too long.', requestId: 'abc' }])
  })

  it('ignores a malformed frame instead of aborting the stream', async () => {
    const body = 'event: x\ndata: {not json\n\nevent: complete\ndata: {"step":"complete","status":"completed","attempt":null,"elapsed_ms":1,"data":{}}\n\n'
    const got: StreamEvent[] = []
    await streamQuery('q', { fetchImpl: (async () => new Response(body)) as typeof fetch, onEvent: (e) => got.push(e) })
    expect(got).toHaveLength(1)
  })

  it('throws ApiError with Retry-After for 429 and the FastAPI detail for 422', async () => {
    const mk = (status: number, body: unknown, headers: Record<string, string> = {}) =>
      (async () => new Response(JSON.stringify(body), { status, headers })) as typeof fetch
    await expect(streamQuery('q', { fetchImpl: mk(429, { detail: 'Rate limit exceeded. Please slow down.', request_id: 'r1' }, { 'retry-after': '17' }), onEvent: () => {} }))
      .rejects.toMatchObject({ name: 'ApiError', status: 429, retryAfter: 17, message: 'Rate limit exceeded. Please slow down.', requestId: 'r1' })
    await expect(streamQuery('q', { fetchImpl: mk(422, { detail: [{ msg: 'String should have at least 3 characters' }] }), onEvent: () => {} }))
      .rejects.toMatchObject({ status: 422, message: 'String should have at least 3 characters' })
  })

  it('survives a non-JSON error body such as a proxy error page', async () => {
    const f = (async () => new Response('<html>502 Bad Gateway</html>', { status: 502 })) as typeof fetch
    const err = await streamQuery('q', { fetchImpl: f, onEvent: () => {} }).catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(502)
  })

  it('propagates an abort', async () => {
    const ac = new AbortController()
    const f = (async (_u: unknown, init: RequestInit) => {
      const body = new ReadableStream({ start(c) { init.signal?.addEventListener('abort', () => c.error(new DOMException('aborted', 'AbortError'))) } })
      return new Response(body)
    }) as typeof fetch
    const p = streamQuery('q', { fetchImpl: f, signal: ac.signal, onEvent: () => {} })
    ac.abort()
    await expect(p).rejects.toMatchObject({ name: 'AbortError' })
  })
})
