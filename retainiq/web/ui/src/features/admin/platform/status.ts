import { LATENCY_WARN_MS, PROVIDER_LABEL, ms } from './format'
import type { Latency } from './types'

type Tone = 'good' | 'warn' | 'bad' | 'none'
/** The platform status from the latest provider probes. With no probes yet it says so instead of claiming everything is fine. */
export function gatewayStatus(latency: Latency[]): { tone: Tone; text: string; detail: string[] } {
  const probed = latency.filter((l) => l.probes > 0 || l.last_probe_at)
  if (!probed.length) return { tone: 'none', text: 'No gateway checks recorded yet', detail: [] }
  const down = probed.filter((l) => l.last_ok === 0)
  if (down.length) return { tone: 'bad', text: 'Gateway problem', detail: down.map((l) => `${PROVIDER_LABEL[l.provider]}: the latest check failed.`) }
  const slow = probed.filter((l) => (l.p95_ms ?? 0) > LATENCY_WARN_MS)
  if (slow.length) return { tone: 'warn', text: 'Elevated gateway latency', detail: slow.map((l) => `${PROVIDER_LABEL[l.provider]}: 95th percentile ${ms(l.p95_ms)} (above ${LATENCY_WARN_MS} ms).`) }
  return { tone: 'good', text: 'All gateways responding', detail: [] }
}

