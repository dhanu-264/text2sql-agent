import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { SseParser } from '../lib/sse'
import type { Examples, Health, StepEvent } from '../types'

const dir = join(dirname(fileURLToPath(import.meta.url)), 'fixtures')

/** Real SSE bodies captured from the running backend (see scripts/capture_fixtures.py). */
export const rawStream = (name: string): string => readFileSync(join(dir, `${name}.sse`), 'utf8')

export function events(name: string): StepEvent[] {
  return new SseParser().push(rawStream(name) + '\n\n').map((m) => JSON.parse(m.data) as StepEvent)
}
export const health = (): Health => JSON.parse(readFileSync(join(dir, 'health.json'), 'utf8')) as Health
export const examples = (): Examples => JSON.parse(readFileSync(join(dir, 'examples.json'), 'utf8')) as Examples

/** A fetch() that serves a fixture as a chunked stream (chunk size controls how frames get split). */
export function streamFetch(name: string, chunkSize = 97): typeof fetch {
  return (async () => {
    const bytes = new TextEncoder().encode(rawStream(name))
    let i = 0
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (i >= bytes.length) return controller.close()
        controller.enqueue(bytes.slice(i, i + chunkSize))
        i += chunkSize
      },
    })
    return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } })
  }) as typeof fetch
}

export const benchmark = (): unknown => JSON.parse(readFileSync(join(dir, 'benchmark.json'), 'utf8'))
