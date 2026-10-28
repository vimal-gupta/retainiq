import { AlertTriangle, Brain, CreditCard, Mail, MessageCircle, RefreshCw, Server, Smartphone, Radio, type LucideIcon } from 'lucide-react'
import { CardHead, KBadge, KBtn, KCard, cx } from '../../../components/kit'
import { fmtN } from '../../../lib/format'
import { LATENCY_WARN_MS, PROVIDER_LABEL, inr, ms, pct } from './format'
import type { Classifier, FailedPayment, InvoiceRow, Latency, LlmUsage, UsageRow } from './types'

const PROVIDER_ICON: Record<string, LucideIcon> = { whatsapp: MessageCircle, sms: Smartphone, email: Mail }

/** Module 2: messaging provider latency and the AI figures. Bars are drawn to one scale: p95 behind, p50 in front. */
export function GatewayModule({ latency, llm, classifier, onRunChecks }: { latency: Latency[]; llm: LlmUsage[]; classifier: Classifier; onRunChecks: () => void }) {
  const month = llm.reduce((m, r) => (r.month > m ? r.month : m), '')
  const mine = llm.filter((r) => r.month === month)
  const tokens = mine.reduce((a, r) => a + r.total_tokens, 0), requests = mine.reduce((a, r) => a + r.requests, 0)
  const anyProbe = latency.some((l) => l.probes > 0)
  return (
    <KCard id="gatewaycard">
      <CardHead icon={Server} title="Gateways & AI" sub="Latency, last 24 hours" right={<KBtn variant="outline" id="runchecks" icon={Radio} onClick={onRunChecks}>Run check</KBtn>} />
      <ul className="space-y-4 px-4">
        {latency.map((g) => {
          const Icon = PROVIDER_ICON[g.provider] ?? Server
          const scale = Math.max(LATENCY_WARN_MS, g.p95_ms ?? 0)
          return (
            <li key={g.provider}>
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-semibold"><Icon size={14} className="shrink-0 text-accent" aria-hidden="true" /><span className="truncate">{PROVIDER_LABEL[g.provider]}</span></span>
                {g.probes ? <KBadge tone={g.last_ok === 0 ? 'bad' : (g.ok_rate ?? 1) < 0.99 ? 'warn' : 'good'}>{pct(g.ok_rate)} up</KBadge> : <span className="text-[11px] text-muted">No checks yet</span>}
              </div>
              {g.probes > 0 && (
                <>
                  <div className="relative mt-2 h-2.5 rounded-full bg-soft" role="img" aria-label={`median ${ms(g.p50_ms)}, 95th percentile ${ms(g.p95_ms)}`}>
                    <div className="absolute inset-y-0 left-0 rounded-full bg-accent opacity-40" style={{ width: Math.min(100, ((g.p95_ms ?? 0) / scale) * 100) + '%' }} />
                    <div className="absolute inset-y-0 left-0 rounded-full bg-accent" style={{ width: Math.min(100, ((g.p50_ms ?? 0) / scale) * 100) + '%' }} />
                  </div>
                  <div className="mt-1 flex justify-between text-[11px] tabular-nums text-muted"><span>p50 <b className="text-fg">{ms(g.p50_ms)}</b></span><span>p95 <b className={cx((g.p95_ms ?? 0) > LATENCY_WARN_MS ? 'text-warn' : 'text-fg')}>{ms(g.p95_ms)}</b></span></div>
                </>
              )}
            </li>
          )
        })}
      </ul>
      {!anyProbe && <p className="px-4 pt-2 text-[11px] text-muted">Latency appears once the messaging gateway has recorded checks. Press Run check to record one now.</p>}
      <div className="mt-4 border-t border-border p-4">
        <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-muted"><Brain size={14} aria-hidden="true" />AI intent classifier · 30 days</div>
        <div className="grid grid-cols-3 gap-3">
          <div><div className="text-xl font-bold tabular-nums">{classifier.accuracy == null ? '—' : pct(classifier.accuracy)}</div><div className="text-[11px] text-muted">{classifier.accuracy == null ? 'Not measured yet' : 'Accuracy'}</div></div>
          <div><div className="text-xl font-bold tabular-nums">{fmtN(tokens)}</div><div className="text-[11px] text-muted">Tokens this month</div></div>
          <div><div className="text-xl font-bold tabular-nums">{fmtN(requests)}</div><div className="text-[11px] text-muted">AI requests</div></div>
        </div>
      </div>
    </KCard>
  )
}

/** Module 3: failed payments and clinics near their message limit, from the internal ledger and the month's volumes. */
export function BillingModule({ failed, usage, invoices, onRecord }: { failed: FailedPayment[]; usage: UsageRow[]; invoices: InvoiceRow[]; onRecord: (i: InvoiceRow) => void }) {
  return (
    <KCard id="billingcard">
      <CardHead icon={CreditCard} title="Subscriptions & metering" sub="Billing ledger and message limits" />
      <div className="px-4 pb-1 text-[11px] font-semibold uppercase tracking-wide text-muted">Failed payments</div>
      {!failed.length ? <p className="px-4 pb-3 text-[13px] text-muted">No failed payments waiting.</p> : (
        <ul className="divide-y divide-border" id="failedlist">
          {failed.map((f) => (
            <li key={f.payment_id} className="flex items-center gap-3 px-4 py-2.5">
              <span className="grid h-7 w-7 shrink-0 place-items-center rounded-md bg-bad-bg text-bad"><AlertTriangle size={14} aria-hidden="true" /></span>
              <div className="min-w-0 flex-1"><div className="truncate text-[13px] font-semibold">{f.name} <span className="font-normal tabular-nums text-muted">· {inr(f.amount_paise)}</span></div>
                <div className="truncate text-xs text-muted">{f.note || 'No reason noted'} · {f.next_followup_on ? `follow up ${f.next_followup_on}${f.followup_due ? ' (due)' : ''}` : 'no follow-up date'}</div></div>
              <KBtn variant="outline" icon={RefreshCw} onClick={() => { const i = invoices.find((x) => x.invoice_id === f.invoice_id); if (i) onRecord(i) }}>Record payment</KBtn>
            </li>
          ))}
        </ul>
      )}
      <div className="border-t border-border px-4 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-wide text-muted">Approaching message limit</div>
      {!usage.length ? <p className="px-4 pb-4 text-[13px] text-muted">No clinic is near its monthly message limit.</p> : (
        <ul className="space-y-3 px-4 pb-4 pt-1" id="usagelist">
          {usage.map((u) => (
            <li key={u.slug}>
              <div className="flex justify-between text-[13px]"><span className="font-semibold">{u.name}</span><span className={cx('font-semibold tabular-nums', u.level === 'over' ? 'text-bad' : 'text-warn')}>{u.level === 'over' ? 'Over limit' : pct(u.usage_pct, 0)}</span></div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-soft" role="img" aria-label={pct(u.usage_pct, 0)}><div className="h-full rounded-full" style={{ width: Math.min(100, u.usage_pct * 100) + '%', background: u.level === 'over' ? 'var(--err)' : 'var(--warn)' }} /></div>
              <div className="mt-0.5 text-[11px] tabular-nums text-muted">{fmtN(u.messages_month)} of {fmtN(u.message_limit)} messages</div>
            </li>
          ))}
        </ul>
      )}
    </KCard>
  )
}
