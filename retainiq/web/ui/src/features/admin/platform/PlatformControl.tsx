import { AlertTriangle, Building2, DollarSign, Gauge, Send, ShieldCheck, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { api } from '../../../api/client'
import { useToast } from '../../../components/Toast'
import { Delta, KBadge, Kpi } from '../../../components/kit'
import { fmtN } from '../../../lib/format'
import { PaymentDialog } from './BillingPanel'
import { BillingModule, GatewayModule } from './Modules'
import { TenantHealth } from './TenantHealth'
import { gatewayStatus } from './status'
import { CHANNEL_LABEL, inrCompact, pct } from './format'
import type { InvoiceRow, PlatformBilling, PlatformOverview } from './types'

const round1 = (x: number) => Math.round(x * 10) / 10

/** The superadmin's main page, laid out as in the design: status, alert, four platform metrics, then tenants beside gateways and billing. */
export function PlatformControl({ onBilling }: { onBilling: (slug: string) => void }) {
  const toast = useToast()
  const [ov, setOv] = useState<PlatformOverview | null>(null)
  const [bill, setBill] = useState<PlatformBilling | null>(null)
  const [err, setErr] = useState('')
  const [dismissed, setDismissed] = useState(false)
  const [paying, setPaying] = useState<InvoiceRow | null>(null)

  const load = useCallback(async () => {
    try { const [o, b] = await Promise.all([api<PlatformOverview>('/api/admin/platform/overview'), api<PlatformBilling>('/api/admin/platform/billing')]); setOv(o); setBill(b); setErr('') }
    catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { void load() }, [load])

  const runChecks = async () => {
    try {
      const r = await api<{ checked: number; ok: number; failed: number }>('/api/admin/platform/probes/run', { method: 'POST' })
      toast(r.checked ? `${r.checked} number${r.checked === 1 ? '' : 's'} checked: ${r.ok} OK, ${r.failed} failed.` : 'No connected WhatsApp numbers to check.'); setDismissed(false); await load()
    } catch (e) { toast((e as Error).message) }
  }

  if (err) return <p className="text-[13px] text-warn" role="alert">{err}</p>
  if (!ov || !bill) return <p className="text-[13px] text-muted">Loading…</p>
  const s = ov.summary, st = gatewayStatus(ov.latency)
  const attempted = ov.delivery.reduce((a, d) => a + d.attempted, 0), delivered = ov.delivery.reduce((a, d) => a + d.delivered, 0)
  const msgChange = s.messages_prev_month ? round1(((s.messages_month - s.messages_prev_month) / s.messages_prev_month) * 100) : null

  return (
    <div className="space-y-4" id="platformcontrol">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div><h1 className="text-xl font-bold tracking-tight">Platform control</h1><p className="text-[13px] text-muted">Tenant health, delivery and billing across every clinic</p></div>
        <span id="pstatus">{st.tone === 'good' ? <KBadge tone="good" icon={ShieldCheck}>All systems operational</KBadge>
          : st.tone === 'none' ? <KBadge>No gateway checks recorded yet</KBadge> : <KBadge tone={st.tone === 'bad' ? 'bad' : 'warn'} icon={AlertTriangle}>{st.text}</KBadge>}</span>
      </div>

      {st.detail.length > 0 && !dismissed && (
        <div role="alert" className="flex items-start gap-3 rounded-xl border border-warn bg-warn-bg px-4 py-3 text-warn">
          <AlertTriangle size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
          <div className="min-w-0 flex-1 text-[13px]">{st.detail.map((d) => <p key={d}>{d}</p>)}</div>
          <button type="button" aria-label="Dismiss alert" onClick={() => setDismissed(true)} className="!min-h-0 rounded !border-0 !bg-transparent !p-1 !text-warn hover:!bg-card/50"><X size={15} aria-hidden="true" /></button>
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi id="pk-tenants" icon={Building2} label="Active tenants" value={fmtN(s.active_tenants)}>
          <div className="mt-3 flex flex-wrap gap-x-3 text-[11px] tabular-nums text-muted"><span><b className="text-fg">{s.tenants_basic}</b> Basic</span><span><b className="text-fg">{s.tenants_pro}</b> Pro</span><span><b className="text-fg">{s.tenants_enterprise}</b> Enterprise</span></div>
          <div className="mt-1 text-[11px] text-muted">{s.trial_tenants} on trial · {s.at_risk_tenants} at risk · {s.no_plan_tenants} without a plan</div>
        </Kpi>
        <Kpi id="pk-mrr" icon={DollarSign} label="MRR" value={inrCompact(s.mrr_paise)} foot={<span className="tabular-nums">ARR {inrCompact(s.arr_paise)}</span>}>
          <div className="mt-2 flex flex-wrap gap-x-3 text-[11px] tabular-nums"><span className="text-good">+{inrCompact(s.expansion_mrr_paise + s.new_mrr_paise)} new &amp; expansion</span><span className="text-bad">−{inrCompact(s.churned_mrr_paise + s.contraction_mrr_paise)} churn</span><span className="text-muted">net {s.net_new_mrr_paise < 0 ? '−' : '+'}{inrCompact(Math.abs(s.net_new_mrr_paise))}</span></div>
        </Kpi>
        <Kpi id="pk-messages" icon={Send} label="Messages dispatched" value={fmtN(s.messages_month)} foot="This month, all channels">
          {msgChange != null && <div className="mt-2 flex items-center gap-1.5"><Delta v={msgChange} suffix="%" /><span className="text-xs text-muted">vs. last month</span></div>}
        </Kpi>
        <Kpi id="pk-delivery" icon={Gauge} label="Delivery rate" value={pct(attempted ? delivered / attempted : null)}>
          <div className="mt-3 space-y-1.5 text-xs">
            {ov.delivery.map((d) => <div key={d.channel} className="flex items-center justify-between"><span className="text-muted">{CHANNEL_LABEL[d.channel]}</span>{d.attempted ? <KBadge tone={(d.delivery_rate ?? 1) < 0.98 ? 'warn' : 'good'}>{pct(d.delivery_rate)}</KBadge> : <span className="text-muted">—</span>}</div>)}
          </div>
        </Kpi>
      </div>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <TenantHealth plans={ov.plans} total={s.active_tenants} onBilling={onBilling} onChanged={() => void load()} />
        <div className="space-y-4">
          <GatewayModule latency={ov.latency} llm={ov.llm} classifier={ov.classifier} onRunChecks={() => void runChecks()} />
          <BillingModule failed={bill.failed_payments} usage={bill.usage} invoices={bill.invoices} onRecord={setPaying} />
        </div>
      </div>
      <PaymentDialog invoice={paying} onClose={() => setPaying(null)} onSaved={() => { setPaying(null); void load() }} />
    </div>
  )
}
