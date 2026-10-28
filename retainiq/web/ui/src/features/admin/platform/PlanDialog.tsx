import { useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../../api/client'
import { useConfirm } from '../../../components/ConfirmDialog'
import { Dialog } from '../../../components/Dialog'
import { useToast } from '../../../components/Toast'
import { Warn } from '../../../components/ui'
import { inr } from './format'
import type { Plan, TenantRow } from './types'

/** Start, change or cancel a clinic's subscription. The server records the MRR movement. */
export function PlanDialog({ tenant, plans, onClose, onSaved }: { tenant: TenantRow | null; plans: Plan[]; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const confirm = useConfirm()
  const [plan, setPlan] = useState(''), [status, setStatus] = useState('active'), [days, setDays] = useState('14'), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  useEffect(() => { if (tenant) { setPlan(tenant.plan_id ?? plans[0]?.plan_id ?? ''); setStatus(tenant.subscription_status === 'trial' ? 'trial' : 'active'); setErr('') } }, [tenant, plans])
  const fail = (e: unknown) => setErr(e instanceof ApiError ? e.fullMessage : 'Something went wrong.')
  const save = async (e: FormEvent) => {
    e.preventDefault(); if (!tenant) return
    setBusy(true); setErr('')
    try {
      const j = await api<{ kind: string; mrr_delta_paise: number }>('/api/admin/platform/subscriptions', { body: { slug: tenant.slug, plan_id: plan, status, trial_days: status === 'trial' ? Number(days) || 14 : null } })
      toast(`${tenant.name}: ${j.kind}${j.mrr_delta_paise ? ` (${j.mrr_delta_paise > 0 ? '+' : '−'}${inr(Math.abs(j.mrr_delta_paise))} a month)` : ''}.`); onSaved()
    } catch (x) { fail(x) } finally { setBusy(false) }
  }
  const cancel = async () => {
    if (!tenant || !(await confirm({ message: `Cancel ${tenant.name}'s subscription? Its monthly revenue leaves MRR.`, confirmLabel: 'Cancel subscription' }))) return
    setBusy(true); setErr('')
    try { await api('/api/admin/platform/subscriptions/cancel', { body: { slug: tenant.slug } }); toast(`${tenant.name}: subscription cancelled.`); onSaved() } catch (x) { fail(x) } finally { setBusy(false) }
  }
  return (
    <Dialog open={!!tenant} onClose={onClose} label="Change plan">
      <form onSubmit={save} id="planform">
        <h2>{tenant ? `${tenant.plan_id ? 'Change plan' : 'Set plan'} — ${tenant.name}` : ''}</h2>
        <label>Plan<select id="planpick" value={plan} onChange={(e) => setPlan(e.target.value)}>{plans.map((p) => <option key={p.plan_id} value={p.plan_id}>{`${p.name} — ${inr(p.monthly_price_paise)} a month, ${p.message_limit.toLocaleString('en-IN')} messages`}</option>)}</select></label>
        <label>Status<select id="planstatus" value={status} onChange={(e) => setStatus(e.target.value)}><option value="active">Active (counts towards MRR)</option><option value="trial">Trial (does not count yet)</option></select></label>
        {status === 'trial' && <label>Trial length, days<input id="plandays" inputMode="numeric" value={days} onChange={(e) => setDays(e.target.value)} /></label>}
        <Warn>{err}</Warn>
        <div className="actions">
          {tenant?.plan_id && tenant.subscription_status !== 'cancelled' && <button type="button" className="ghost" disabled={busy} onClick={() => void cancel()}>Cancel subscription</button>}
          <button type="button" className="ghost" onClick={onClose}>Close</button>
          <button type="submit" disabled={busy || !plan}>Save</button>
        </div>
      </form>
    </Dialog>
  )
}
