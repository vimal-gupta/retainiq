import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../../api/client'
import { Dialog } from '../../../components/Dialog'
import { useToast } from '../../../components/Toast'
import { Badge, Card, Empty, Meta, Warn } from '../../../components/ui'
import { fmtN } from '../../../lib/format'
import { inr, pct, thisMonth } from './format'
import type { InvoiceRow, PlatformBilling, TenantRow } from './types'

export function PaymentDialog({ invoice, onClose, onSaved }: { invoice: InvoiceRow | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const [status, setStatus] = useState('paid'), [note, setNote] = useState(''), [follow, setFollow] = useState(''), [ref, setRef] = useState(''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  useEffect(() => { if (invoice) { setStatus('paid'); setNote(''); setFollow(''); setRef(''); setErr('') } }, [invoice])
  const save = async (e: FormEvent) => {
    e.preventDefault(); if (!invoice) return
    setBusy(true); setErr('')
    try {
      await api('/api/admin/platform/payments', { body: { invoice_id: invoice.invoice_id, status, note: note.trim() || null, next_followup_on: follow || null, external_ref: ref.trim() || null } })
      toast(`${invoice.name} ${invoice.period}: payment ${status}.`); onSaved()
    } catch (x) { setErr(x instanceof ApiError ? x.fullMessage : 'Something went wrong.') } finally { setBusy(false) }
  }
  return (
    <Dialog open={!!invoice} onClose={onClose} label="Record payment">
      <form onSubmit={save} id="payform">
        <h2>{invoice ? `Record payment — ${invoice.name}, ${invoice.period}` : ''}</h2>
        {invoice && <div className="sub2">{inr(invoice.amount_paise)} due {invoice.due_on}</div>}
        <label>What happened<select id="paystatus" value={status} onChange={(e) => setStatus(e.target.value)}><option value="paid">Paid in full</option><option value="failed">Payment failed</option><option value="pending">Pending</option></select></label>
        <label>Reference (bank or UPI, optional)<input id="payref" maxLength={80} autoComplete="off" value={ref} onChange={(e) => setRef(e.target.value)} /></label>
        <label>Note<input id="paynote" maxLength={200} autoComplete="off" placeholder="e.g. card declined" value={note} onChange={(e) => setNote(e.target.value)} /></label>
        {status !== 'paid' && <label>Follow up on<input id="payfollow" type="date" value={follow} onChange={(e) => setFollow(e.target.value)} /></label>}
        <Warn>{err}</Warn>
        <div className="actions"><button type="button" className="ghost" onClick={onClose}>Cancel</button><button type="submit" disabled={busy}>Save</button></div>
        <Meta>No card or bank details are stored. Marking an invoice paid also clears a past-due subscription when nothing else is overdue.</Meta>
      </form>
    </Dialog>
  )
}

function InvoiceForm({ tenants, onSaved }: { tenants: TenantRow[]; onSaved: () => void }) {
  const toast = useToast()
  const planned = tenants.filter((t) => t.plan_id)
  const [slug, setSlug] = useState(''), [period, setPeriod] = useState(thisMonth()), [due, setDue] = useState(''), [err, setErr] = useState('')
  const save = async () => {
    setErr('')
    try {
      const j = await api<{ amount_paise: number; period: string }>('/api/admin/platform/invoices', { body: { slug: slug || planned[0]?.slug, period, due_on: due || null } })
      toast(`Invoice ${j.period} created for ${inr(j.amount_paise)}.`); onSaved()
    } catch (x) { setErr(x instanceof ApiError ? x.fullMessage : 'Something went wrong.') }
  }
  return (
    <div className="sub" id="invform">
      <b>Create an invoice</b>
      <div className="row">
        <label>Clinic<select id="invclinic" value={slug || planned[0]?.slug || ''} onChange={(e) => setSlug(e.target.value)}>{planned.map((t) => <option key={t.slug} value={t.slug}>{t.name}</option>)}</select></label>
        <label>Month<input id="invperiod" placeholder="2026-10" maxLength={7} value={period} onChange={(e) => setPeriod(e.target.value)} /></label>
      </div>
      <div className="row">
        <label>Due on (optional, default 14 days)<input id="invdue" type="date" value={due} onChange={(e) => setDue(e.target.value)} /></label>
        <span style={{ alignSelf: 'end' }}><button type="button" id="invcreate" onClick={() => void save()} disabled={!planned.length}>Create invoice</button></span>
      </div>
      <Warn>{err}</Warn>
      <Meta>The amount is the clinic's plan price. A clinic needs a plan first (Clinics → Set plan).</Meta>
    </div>
  )
}

export function BillingPanel({ focus, onClearFocus }: { focus: string | null; onClearFocus: () => void }) {
  const [data, setData] = useState<PlatformBilling | null>(null)
  const [tenants, setTenants] = useState<TenantRow[]>([])
  const [err, setErr] = useState('')
  const [paying, setPaying] = useState<InvoiceRow | null>(null)
  const load = useCallback(async () => {
    try {
      const [b, t] = await Promise.all([api<PlatformBilling>('/api/admin/platform/billing'), api<TenantRow[]>('/api/admin/platform/tenants')])
      setData(b); setTenants(t); setErr('')
    } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { void load() }, [load])
  if (err) return <Warn>{err}</Warn>
  if (!data) return <Meta>Loading…</Meta>
  const invoices = focus ? data.invoices.filter((i) => i.slug === focus) : data.invoices
  const focusName = focus ? tenants.find((t) => t.slug === focus)?.name ?? focus : null
  return (
    <>
      <div className="charts">
        <Card title="Failed payments" className="billcard">
          {!data.failed_payments.length ? <Empty>No failed payments waiting.</Empty> : (
            <div className="rows" id="failedlist">
              {data.failed_payments.map((f) => (
                <div className="fu" key={f.payment_id}>
                  <div className="who"><b>{f.name}</b> · {f.period} · {inr(f.amount_paise)}<div className="sub2">{f.note || 'No reason noted'} · {f.next_followup_on ? <>follow up {f.next_followup_on}{f.followup_due ? <> <Badge cls="overdue">due</Badge></> : null}</> : 'no follow-up date'}</div></div>
                  <div className="act"><button type="button" className="ghost sm" onClick={() => { const i = data.invoices.find((x) => x.invoice_id === f.invoice_id); if (i) setPaying(i) }}>Record payment</button></div>
                </div>
              ))}
            </div>
          )}
        </Card>
        <Card title="Approaching message limits" className="billcard">
          {!data.usage.length ? <Empty>No clinic is near its monthly message limit.</Empty> : (
            <div className="rows" id="usagelist">
              {data.usage.map((u) => (
                <div className="fu" key={u.slug}>
                  <div className="who"><b>{u.name}</b><div className="sub2">{fmtN(u.messages_month)} of {fmtN(u.message_limit)} messages</div></div>
                  <div className="act"><div className="meter wide" role="img" aria-label={pct(u.usage_pct, 0)}><i className={u.level} style={{ width: Math.min(100, u.usage_pct * 100) + '%' }} /></div><Badge cls={u.level === 'over' ? 'high' : 'unknown'}>{u.level === 'over' ? 'Over limit' : pct(u.usage_pct, 0)}</Badge></div>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
      <Card title={focusName ? `Invoices — ${focusName}` : 'Recent invoices'}>
        {focus && <div className="actions" style={{ justifyContent: 'flex-start' }}><button type="button" className="ghost sm" onClick={onClearFocus}>Show all clinics</button></div>}
        <div className="tablewrap">
          <table className="dt" id="invoicetable">
            <thead><tr><th>Clinic</th><th>Month</th><th>Amount</th><th>Due</th><th>Status</th><th><span className="sr">Actions</span></th></tr></thead>
            <tbody>
              {invoices.map((i) => (
                <tr key={i.invoice_id}>
                  <td>{i.name}</td><td>{i.period}</td><td>{inr(i.amount_paise)}</td><td>{i.due_on}</td>
                  <td><Badge cls={i.status === 'paid' ? 'completed' : i.overdue ? 'overdue' : 'unknown'}>{i.status === 'open' && i.overdue ? 'Overdue' : i.status}</Badge></td>
                  <td className="rowacts">{i.status === 'open' && <button type="button" className="ghost sm" onClick={() => setPaying(i)}>Record payment</button>}</td>
                </tr>
              ))}
              {!invoices.length && <tr><td colSpan={6} className="empty">No invoices yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </Card>
      <InvoiceForm tenants={tenants} onSaved={() => void load()} />
      <PaymentDialog invoice={paying} onClose={() => setPaying(null)} onSaved={() => { setPaying(null); void load() }} />
    </>
  )
}
