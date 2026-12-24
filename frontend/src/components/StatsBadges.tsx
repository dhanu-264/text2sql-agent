import { formatAge, formatMs, formatNumber, formatUsd, truncate } from '../lib/format'
import type { AgentResult } from '../types'
import { BoltIcon, RetryIcon } from './Icons'
import { Badge } from './ui'

export function StatsBadges({ result, wallMs }: { result: AgentResult; wallMs?: number | null }) {
  const cache = result.cache
  const hit = Boolean(cache?.hit)
  const total = result.timings_ms.total
  const tokens = result.usage.input_tokens + result.usage.output_tokens
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="stats">
      {hit ? (
        <Badge tone="green" testId="cache-badge" title={cache?.matched_question ? `Matched: “${cache.matched_question}”` : undefined}>
          <BoltIcon width={12} height={12} /> Cache hit · {formatMs(total)}
        </Badge>
      ) : (
        <Badge tone="blue" testId="cache-badge" title={wallMs ? `${formatMs(wallMs)} end-to-end including network` : undefined}>
          {cache?.enabled === false ? 'Live · cache off' : 'Live · cache miss'} · {formatMs(total)}
        </Badge>
      )}
      {hit && cache && (
        <Badge tone="green" title={cache.matched_question ?? undefined}>
          {cache.exact ? 'exact match' : `${Math.round((cache.score ?? 0) * 100)}% similar`}
          {cache.age_seconds != null && ` · cached ${formatAge(cache.age_seconds)}`}
        </Badge>
      )}
      {hit && cache && cache.saved_tokens > 0 && <Badge tone="violet">saved {formatNumber(cache.saved_tokens)} tokens</Badge>}
      {!hit && tokens > 0 && <Badge title={`${formatNumber(result.usage.input_tokens)} in / ${formatNumber(result.usage.output_tokens)} out`}>{formatNumber(tokens)} tokens</Badge>}
      {!hit && result.estimated_cost_usd != null && <Badge>{formatUsd(result.estimated_cost_usd)}</Badge>}
      {result.retries > 0 && <Badge tone="amber"><RetryIcon width={12} height={12} /> {result.retries} {result.retries === 1 ? 'retry' : 'retries'}</Badge>}
      {result.status === 'success' && <Badge>{formatNumber(result.row_count)} {result.row_count === 1 ? 'row' : 'rows'}{result.limit_applied && result.row_count >= 500 ? ' (limit 500)' : ''}</Badge>}
      {result.model && <Badge title="Model that wrote the SQL">{truncate(result.model, 28)}</Badge>}
    </div>
  )
}
