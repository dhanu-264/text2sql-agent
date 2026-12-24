import type { BenchmarkResponse, Examples, Health } from '../types'
import { ApiError, errorFromResponse } from './sse'

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? ''

async function getJson<T>(path: string, signal?: AbortSignal, fetchImpl: typeof fetch = fetch): Promise<T> {
  const res = await fetchImpl(`${API_BASE}${path}`, { headers: { Accept: 'application/json' }, signal })
  if (!res.ok) throw await errorFromResponse(res)
  return (await res.json()) as T
}

export const getHealth = (signal?: AbortSignal, f?: typeof fetch) => getJson<Health>('/api/health', signal, f)
export const getExamples = (signal?: AbortSignal, f?: typeof fetch) => getJson<Examples>('/api/examples', signal, f)
export const getBenchmark = (signal?: AbortSignal, f?: typeof fetch) => getJson<BenchmarkResponse>('/api/benchmark', signal, f)

/** Health returns 503 with a JSON body when Postgres is down: surface that body instead of throwing. */
export async function getHealthLenient(signal?: AbortSignal, fetchImpl: typeof fetch = fetch): Promise<Health | null> {
  try {
    const res = await fetchImpl(`${API_BASE}/api/health`, { signal })
    if (res.ok || res.status === 503) return (await res.json()) as Health
    return null
  } catch (e) {
    if (e instanceof ApiError || e instanceof TypeError || (e instanceof DOMException && e.name !== 'AbortError')) return null
    throw e
  }
}

export function friendlyError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 429) return `You're sending requests too quickly${e.retryAfter ? `: try again in ${e.retryAfter}s` : ''}.`
    if (e.status === 503) return 'The server is busy. Please try again in a few seconds.'
    if (e.status === 504) return 'The query took too long and was stopped.'
    if (e.status === 422) return e.message
    return e.message
  }
  if (e instanceof DOMException && e.name === 'AbortError') return 'Cancelled.'
  if (e instanceof TypeError) return 'Cannot reach the server. Is the API running?'
  return e instanceof Error ? e.message : 'Something went wrong.'
}
