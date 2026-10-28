import { useState, type FormEvent } from 'react'
import { commit, ApiError } from '../../api/client'
import { useSession } from '../../app/session'
import { Dialog } from '../../components/Dialog'
import { Btn, Meta, Warn } from '../../components/ui'
import { dowDate, uuid } from '../../lib/format'
import type { FollowItem, Origin } from './types'
import { useAfterChange } from './useRefresh'

function DoneForm({ item, name, from, onClose }: { item: FollowItem; name: string; from: Origin; onClose: () => void }) {
  const after = useAfterChange()
  const [key] = useState(uuid)
  const [outcome, setOutcome] = useState('completed'), [note, setNote] = useState(''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      await commit('followup_done', { reminder_id: item.reminder_id, outcome, note: note.trim() || null }, key)
      onClose(); after(from)
    } catch (x) { setErr((x as ApiError).message) } finally { setBusy(false) }
  }
  return (
    <form onSubmit={submit}>
      <h2>Close follow-up — {name}</h2>
      <Meta>{item.reason || (item.title || '').replace(/^Follow up:\s*/, '')}{item.due_date ? ' · due ' + dowDate(item.due_date) : ''}</Meta>
      <label>Outcome
        <select id="foutcome" value={outcome} onChange={(e) => setOutcome(e.target.value)}>
          <option value="completed">Done: the patient was contacted</option><option value="dismissed">No longer needed</option>
        </select>
      </label>
      <label>Note (optional)<input id="fnote" maxLength={200} autoComplete="off" placeholder="e.g. called, booked a visit for Friday" value={note} onChange={(e) => setNote(e.target.value)} /></label>
      <Warn>{err}</Warn>
      <div className="actions"><Btn ghost onClick={onClose}>Cancel</Btn><button type="submit" disabled={busy}>Save</button></div>
    </form>
  )
}

/** "Mark done": closes a follow-up as done or no longer needed. Hidden without followup.manage. `patientId` is kept for callers; refresh goes through the app context. */
export function DoneButton({ item, name, from }: { item: FollowItem; name: string; from: Origin; patientId?: string }) {
  const { can } = useSession()
  const [open, setOpen] = useState(false)
  if (!can('followup.manage')) return null
  return (
    <>
      <Btn ghost sm onClick={() => setOpen(true)}>Mark done</Btn>
      <Dialog open={open} onClose={() => setOpen(false)} label="Close follow-up"><DoneForm item={item} name={name} from={from} onClose={() => setOpen(false)} /></Dialog>
    </>
  )
}
