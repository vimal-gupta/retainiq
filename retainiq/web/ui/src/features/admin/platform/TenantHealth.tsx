import { AlertTriangle, Building2, Pencil, Receipt, ShieldAlert, ShieldCheck } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { api } from '../../../api/client'
import { CardHead, KBadge, KBtn, KCard, KSeg, SearchBox, cx, type Tone } from '../../../components/kit'
import { fmtN } from '../../../lib/format'
import { PlanDialog } from './PlanDialog'
import { STATUS_LABEL, TIER_LABEL, pct } from './format'
import type { Plan, TenantRow } from './types'

const STATUS_TONE: Record<string, Tone> = { active: 'good', trial: 'info', at_risk: 'bad', no_plan: 'warn', cancelled: 'neutral' }
const Health = ({ t }: { t: TenantRow }) =>
  t.health_label === 'healthy' ? <KBadge tone="good" icon={ShieldCheck}>{t.health_score} Healthy</KBadge>
  : t.health_label === 'watch' ? <KBadge tone="warn" icon={AlertTriangle}>{t.health_score} Watch</KBadge>
  : <KBadge tone="bad" icon={ShieldAlert}>{t.health_score} At risk</KBadge>

/** Module 1 of the platform control page: every clinic with plan, volumes and health. Counts only; who the patients are is never shown. */
export function TenantHealth({ plans, total, onBilling, onChanged }: { plans: Plan[]; total: number; onBilling: (slug: string) => void; onChanged: () => void }) {
  const [rows, setRows] = useState<TenantRow[] | null>(null)
  const [q, setQ] = useState(''), [tier, setTier] = useState('All'), [status, setStatus] = useState('All')
  const [err, setErr] = useState('')
  const [editing, setEditing] = useState<TenantRow | null>(null)

  const load = useCallback(async () => {
    const p = new URLSearchParams()
    if (q.trim()) p.set('q', q.trim())
    if (tier !== 'All') p.set('tier', tier.toLowerCase())
    if (status !== 'All') p.set('status', status.toLowerCase().replace(' ', '_'))
    try { setRows(await api<TenantRow[]>('/api/admin/platform/tenants?' + p)); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [q, tier, status])
  useEffect(() => { const t = setTimeout(() => void load(), q ? 250 : 0); return () => clearTimeout(t) }, [load, q])

  return (
    <KCard className="min-w-0" id="tenantcard">
      <CardHead icon={Building2} title="Tenant health" sub={`${rows?.length ?? 0} of ${total} clinics shown`} />
      <div className="flex flex-wrap items-center gap-2 px-4 pb-3">
        <SearchBox id="tsearch" value={q} onChange={setQ} placeholder="Search tenants" className="w-full sm:w-56" />
        <KSeg label="Plan" options={['All', 'Basic', 'Pro', 'Enterprise']} value={tier} onChange={setTier} idPrefix="tier-" />
        <KSeg label="Status" options={['All', 'Active', 'Trial', 'At risk', 'No plan']} value={status} onChange={setStatus} idPrefix="status-" />
      </div>
      {err && <p className="px-4 pb-2 text-[13px] text-warn" role="alert">{err}</p>}
      <div className="relative overflow-x-auto border-t border-border">
        <table id="tenanttable" className="w-full min-w-[820px] text-left text-[13px]">
          <thead>
            <tr className="text-[11px] uppercase tracking-wide text-muted">
              {['Tenant', 'Plan', 'Active patients', 'Msgs / month', 'Health', ''].map((h, i) => <th key={i} scope="col" className={cx('px-4 py-2 font-semibold', i === 2 || i === 3 ? 'text-right' : '')}>{h || <span className="sr-only">Actions</span>}</th>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows?.map((t) => (
              <tr key={t.slug} className="hover:bg-soft/60">
                <td className="px-4 py-2.5"><div className="font-semibold">{t.name}</div><div className="mt-0.5 flex items-center gap-1.5"><span className="font-mono text-[11px] text-muted">{t.slug}</span><KBadge tone={STATUS_TONE[t.display_status]}>{STATUS_LABEL[t.display_status]}</KBadge></div></td>
                <td className="px-4 py-2.5 text-muted">{t.tier ? TIER_LABEL[t.tier] : '—'}<div className="text-[11px]">{t.subscription_status ? t.subscription_status.replace('_', ' ') : 'no subscription'}</div></td>
                <td className="px-4 py-2.5 text-right tabular-nums">{fmtN(t.active_patients)}<div className="text-[11px] text-muted">of {fmtN(t.patients_total)}</div></td>
                <td className="px-4 py-2.5 text-right tabular-nums">{fmtN(t.messages_month)}
                  {t.usage_pct != null && (
                    <div className="ml-auto mt-1 h-1.5 w-24 overflow-hidden rounded-full bg-soft" role="img" aria-label={`${pct(t.usage_pct, 0)} of the plan limit`}>
                      <div className="h-full rounded-full" style={{ width: Math.min(100, t.usage_pct * 100) + '%', background: t.usage_pct >= 1 ? 'var(--err)' : t.usage_pct >= 0.8 ? 'var(--warn)' : 'var(--accent)' }} />
                    </div>
                  )}
                </td>
                <td className="px-4 py-2.5"><Health t={t} /></td>
                <td className="px-4 py-2.5"><div className="flex justify-end gap-1"><KBtn variant="outline" icon={Receipt} onClick={() => onBilling(t.slug)}>Billing</KBtn><KBtn icon={Pencil} aria-label={`${t.plan_id ? 'Change plan' : 'Set plan'} for ${t.name}`} title={t.plan_id ? 'Change plan' : 'Set plan'} onClick={() => setEditing(t)} /></div></td>
              </tr>
            ))}
            {rows && !rows.length && <tr><td colSpan={6} className="px-4 py-10 text-center text-muted">No tenants match these filters.</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="border-t border-border px-4 py-2.5 text-[11px] text-muted">Counts only. Health = visits recorded + messages sent + a recent sign-in + no overdue invoice (out of 100).</p>
      <PlanDialog tenant={editing} plans={plans} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); void load(); onChanged() }} />
    </KCard>
  )
}
