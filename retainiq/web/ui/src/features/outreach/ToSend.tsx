import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Dialog } from '../../components/Dialog'
import { useToast } from '../../components/Toast'
import { Badge, Card, Empty, Meta, Warn } from '../../components/ui'
import { dowDate } from '../../lib/format'
import { KIND_LABEL, type Queue, type QueueItem } from './types'

/** Steps that have come due. A person reads each message and presses Send; nothing goes out by itself. */
export function ToSend() {
  const { tab, openProfile, refreshDash } = useApp()
  const { can } = useSession()
  const toast = useToast()
  const [q, setQ] = useState<Queue | null>(null)
  const [err, setErr] = useState('')
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState<string | null>(null)
  const [skipping, setSkipping] = useState<QueueItem | null>(null)
  const [reason, setReason] = useState(''), [stop, setStop] = useState(false)

  const load = useCallback(async () => { try { setQ(await api<Queue>('/api/outreach/queue')); setErr('') } catch (e) { setErr((e as Error).message) } }, [])
  useEffect(() => { if (tab === 'outreach') void load() }, [tab, load])

  const sendable = (i: QueueItem) => i.status !== 'sending' && !i.blockers.length
  const act = async (i: QueueItem, what: 'send' | 'retry') => {
    setBusy(i.run_id); setErr('')
    try { await api(`/api/outreach/runs/${i.run_id}/${what}`, { method: 'POST' }); if (what === 'send') toast(`Sent to ${i.patient.name}.`); refreshDash() }
    catch (e) { setErr(e instanceof ApiError ? e.message : 'Something went wrong.') } finally { setBusy(null); await load() }
  }
  const sendPicked = async () => {
    setBusy('batch'); setErr('')
    try {
      const r = await api<{ sent: number; blocked: number; failed: number }>('/api/outreach/send-batch', { body: { ids: [...picked] } })
      toast(`${r.sent} sent${r.blocked ? `, ${r.blocked} not sent` : ''}${r.failed ? `, ${r.failed} failed` : ''}.`); setPicked(new Set()); refreshDash()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(null); await load() }
  }
  const doSkip = async () => {
    if (!skipping) return
    try { await api(`/api/outreach/runs/${skipping.run_id}/skip`, { body: { reason: reason.trim() || null, stop } }); setSkipping(null); setReason(''); setStop(false); await load() }
    catch (e) { setErr((e as Error).message) }
  }
  const toggle = (id: string) => setPicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const ready = q?.items.filter(sendable) ?? []

  return (
    <Card title="Waiting for you to send">
      {q && !q.account_ok && <Warn>WhatsApp is not connected, so nothing can be sent yet. An admin can connect it under Settings.</Warn>}
      {q && ready.length > 0 && can('outreach.send') && (
        <div className="actions" style={{ justifyContent: 'space-between' }}>
          <span className="sub2">{picked.size} selected</span>
          <span style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="ghost sm" onClick={() => setPicked(new Set(ready.slice(0, 20).map((i) => i.run_id)))}>Select up to 20</button>
            <button type="button" id="sendselected" disabled={!picked.size || busy === 'batch'} onClick={() => void sendPicked()}>Send selected ({picked.size})</button>
          </span>
        </div>
      )}
      <div className="rows" id="queuelist">
        {q?.items.map((i) => (
          <div className="qitem" key={i.run_id}>
            {can('outreach.send') && <label className="check pick"><input type="checkbox" aria-label={`Select ${i.patient.name}`} disabled={!sendable(i)} checked={picked.has(i.run_id)} onChange={() => toggle(i.run_id)} /></label>}
            <div className="qbody">
              <div className="qtop"><button type="button" className="lk" onClick={() => openProfile(i.patient.id)}>{i.patient.name}</button>
                <span className="sub2">{KIND_LABEL[i.kind]} · {i.sequence} · step {i.step} · due {dowDate(i.due_on)}</span>
                {i.status === 'failed' && <Badge cls="high">Failed</Badge>}{i.status === 'sending' && <Badge cls="unknown">Sending…</Badge>}</div>
              <div className="qmsg">{i.message}</div>
              <div className="sub2">Template: {i.template}</div>
              {i.blockers.map((b) => <div className="warn" key={b}>{b}</div>)}
              {i.note && <div className="warn">{i.note}</div>}
              {can('outreach.send') && (
                <div className="actions" style={{ justifyContent: 'flex-start' }}>
                  {i.status === 'failed' ? <button type="button" className="sm" disabled={busy === i.run_id} onClick={() => void act(i, 'retry')}>Retry</button>
                    : <button type="button" className="sm" disabled={!sendable(i) || busy === i.run_id} onClick={() => void act(i, 'send')}>Send</button>}
                  <button type="button" className="ghost sm" disabled={i.status === 'sending'} onClick={() => { setSkipping(i); setReason(''); setStop(false) }}>Skip</button>
                </div>
              )}
            </div>
          </div>
        ))}
      </div>
      {q && !q.items.length && <Empty>Nothing is waiting. When a sequence step comes due it appears here for you to review and send.</Empty>}
      <Warn>{err}</Warn>
      <Meta>Messages go to patients who agreed to be contacted, on WhatsApp, at most one a week. Each one is sent only when you press Send.</Meta>
      <Dialog open={!!skipping} onClose={() => setSkipping(null)} label="Skip this message">
        <form id="skipform" onSubmit={(e) => { e.preventDefault(); void doSkip() }}>
          <h2>Skip for {skipping?.patient.name}</h2>
          <label>Reason (optional)<input id="skipreason" maxLength={200} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. already spoke on the phone" /></label>
          <label className="check"><input id="skipstop" type="checkbox" checked={stop} onChange={(e) => setStop(e.target.checked)} /> Also remove this patient from the sequence</label>
          <div className="actions"><button type="button" className="ghost" onClick={() => setSkipping(null)}>Cancel</button><button type="submit">Skip</button></div>
        </form>
      </Dialog>
    </Card>
  )
}
