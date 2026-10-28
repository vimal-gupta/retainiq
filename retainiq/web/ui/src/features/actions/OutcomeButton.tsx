import { useState, type FormEvent } from 'react'
import { commit, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Dialog } from '../../components/Dialog'
import { useToast } from '../../components/Toast'
import { Btn, Meta, Warn } from '../../components/ui'
import { dowDate, uuid } from '../../lib/format'
import type { Origin, VisitRef } from './types'
import { useAfterChange } from './useRefresh'

const OUTCOMES: [string, string][] = [['completed', 'Completed'], ['no_show', 'Did not show up (no-show)'], ['cancelled', 'Cancelled']]

function OutcomeForm({ visit, name, from, onClose }: { visit: VisitRef; name: string; from: Origin; onClose: () => void }) {
  const { can } = useSession()
  const { clinicToday } = useApp()
  const toast = useToast()
  const after = useAfterChange()
  const [key] = useState(uuid)                       // one idempotency key per opening: saving twice is safe
  const future = !!clinicToday && visit.date > clinicToday   // a visit that has not happened yet can only be cancelled
  const options = OUTCOMES.filter(([k]) => !future || k === 'cancelled')
  const [outcome, setOutcome] = useState(options[0][0])
  const [rev, setRev] = useState(''), [notes, setNotes] = useState(''), [last, setLast] = useState(false)
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const done = outcome === 'completed'
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = rev.trim()
      const j = await commit('visit_outcome', {
        visit_id: visit.visit_id, outcome, revenue: done && r ? r : null, notes: notes.trim() || null, complete_treatment: done && last,
      }, key)
      onClose(); toast(j.summary); after(from)
    } catch (x) {
      const ex = x as ApiError
      const fe = Object.entries(ex.fieldErrors ?? {}).map(([k, m]) => `${k}: ${m}`).join('; ')
      setErr(ex.message + (fe ? ' ' + fe : ''))
    } finally { setBusy(false) }
  }
  return (
    <form onSubmit={submit}>
      <h2>Record outcome — {name}</h2>
      <Meta>{dowDate(visit.date, visit.time)}{visit.treatment ? ' · ' + visit.treatment : ''}{future ? ' · upcoming: it can only be cancelled' : ''}</Meta>
      <label>What happened?
        <select id="voutcome" value={outcome} onChange={(e) => setOutcome(e.target.value)}>{options.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
      </label>
      {done && <label>Amount charged, ₹ (optional)<input id="vrev" inputMode="decimal" placeholder="e.g. 1500" autoComplete="off" value={rev} onChange={(e) => setRev(e.target.value)} /></label>}
      {done && can('treatment.manage') && (
        <label className="check"><input type="checkbox" id="vlast" checked={last} onChange={(e) => setLast(e.target.checked)} /> This was the final visit: also mark the treatment as completed</label>
      )}
      <label>Notes (optional)<input id="vnotes" maxLength={500} autoComplete="off" value={notes} onChange={(e) => setNotes(e.target.value)} /></label>
      <Warn>{err}</Warn>
      <div className="actions"><Btn ghost onClick={onClose}>Cancel</Btn><button type="submit" disabled={busy}>Save</button></div>
    </form>
  )
}

/** Opens the record-outcome dialog for a scheduled appointment. Hidden without the visit.outcome permission. */
export function OutcomeButton({ visit, name, from, label }: { visit: VisitRef; name: string; from: Origin; label?: string }) {
  const { can } = useSession()
  const [open, setOpen] = useState(false)
  if (!can('visit.outcome')) return null
  return (
    <>
      <Btn ghost sm onClick={() => setOpen(true)}>{label || 'Record outcome'}</Btn>
      <Dialog open={open} onClose={() => setOpen(false)} label="Record outcome"><OutcomeForm visit={visit} name={name} from={from} onClose={() => setOpen(false)} /></Dialog>
    </>
  )
}
