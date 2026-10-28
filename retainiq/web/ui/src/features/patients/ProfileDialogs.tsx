import { useState, type FormEvent } from 'react'
import { commit, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { Dialog } from '../../components/Dialog'
import { Btn, Meta, Warn } from '../../components/ui'
import { uuid } from '../../lib/format'
import type { Episode } from './types'

const useDone = () => {
  const { invalidateDash, reloadProfile } = useApp()
  return () => { invalidateDash(); reloadProfile() }   // sendable rows and counts on the dashboard change too
}

/* ---- Consent update: staff record the patient's consent / opt-out ---- */
function ConsentForm({ patientId, name, current, onClose }: { patientId: string; name: string; current: string; onClose: () => void }) {
  const done = useDone()
  const [key] = useState(uuid)
  const [status, setStatus] = useState(current === 'granted' ? 'revoked' : 'granted')
  const [source, setSource] = useState('front_desk'), [note, setNote] = useState(''), [attest, setAttest] = useState(false)
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const granted = status === 'granted'
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      await commit('consent', { patient_id: patientId, status, source, attested: attest, note: note.trim() || null }, key)
      onClose(); done()
    } catch (x) {
      const ex = x as ApiError
      setErr(ex.status === 0 ? 'Network error. Saving again is safe.' : ex.fullMessage)
    } finally { setBusy(false) }
  }
  return (
    <form onSubmit={submit}>
      <h2>Consent for {name}</h2>
      <Meta>Currently: {current}</Meta>
      <label>New status
        <select id="cstatus" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="granted">Agreed to be contacted</option><option value="revoked">Opted out (do not contact)</option>
        </select>
      </label>
      <label>How was this recorded?
        <select id="csource" value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="front_desk">Told us at the front desk</option><option value="phone_call">Phone call</option>
          <option value="intake_form">Written or intake form</option><option value="patient_request">Patient's own message or request</option>
        </select>
      </label>
      <label>Note<input id="cnote" maxLength={200} autoComplete="off" value={note} onChange={(e) => setNote(e.target.value)}
        placeholder={granted && current === 'revoked' ? 'Required: why contact is being re-enabled' : 'Optional'} /></label>
      {granted && <label className="check"><input type="checkbox" id="cattest" checked={attest} onChange={(e) => setAttest(e.target.checked)} /> I confirm the patient agreed to be contacted (reminders, offers)</label>}
      <Warn>{err}</Warn>
      <div className="actions"><Btn ghost onClick={onClose}>Cancel</Btn><button type="submit" disabled={busy}>Save</button></div>
      <Meta>This is recorded in the patient's consent history and the audit log.</Meta>
    </form>
  )
}
export function ConsentDialog(p: { open: boolean; onClose: () => void; patientId: string; name: string; current: string }) {
  return <Dialog open={p.open} onClose={p.onClose} label="Consent"><ConsentForm patientId={p.patientId} name={p.name} current={p.current} onClose={p.onClose} /></Dialog>
}

/* ---- Move a treatment to a later stage (enquiry -> contacted -> booked -> active) ---- */
const STAGE_LIST: [string, string][] = [['contacted', 'Contacted'], ['booked', 'Booked'], ['active', 'Active (treatment under way)']]
const STAGE_ORDER = ['enquiry', 'contacted', 'booked', 'active']
export const OPEN_EP = STAGE_ORDER
export const laterStages = (status: string) => STAGE_LIST.filter(([k]) => STAGE_ORDER.indexOf(k) > STAGE_ORDER.indexOf(status))

function StageForm({ episode, name, onClose }: { episode: Episode; name: string; onClose: () => void }) {
  const done = useDone()
  const [key] = useState(uuid)
  const later = laterStages(episode.status)
  const [stage, setStage] = useState(later[0]?.[0] ?? ''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const save = async () => {
    setBusy(true); setErr('')
    try { await commit('episode_stage', { episode_id: episode.episode_id, stage }, key); onClose(); done() }
    catch (x) { const ex = x as ApiError; setErr(ex.status === 0 ? 'Network error. Saving again is safe.' : ex.message) } finally { setBusy(false) }
  }
  return (
    <div>
      <h2>Update stage — {name}</h2>
      <Meta>{episode.title} · currently {episode.status}</Meta>
      <label>Move to stage<select id="sgstage" value={stage} onChange={(e) => setStage(e.target.value)}>{later.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      <Warn>{err}</Warn>
      <div className="actions"><Btn ghost onClick={onClose}>Cancel</Btn><button type="button" disabled={busy} onClick={save}>Save</button></div>
      <Meta>Stages only move forward. To end a treatment, use Complete.</Meta>
    </div>
  )
}
export function StageDialog(p: { episode: Episode | null; name: string; onClose: () => void }) {
  return <Dialog open={!!p.episode} onClose={p.onClose} label="Update stage">{p.episode && <StageForm episode={p.episode} name={p.name} onClose={p.onClose} />}</Dialog>
}

/* ---- Close a treatment episode (completed / lost) ---- */
function CloseForm({ episode, name, onClose }: { episode: Episode; name: string; onClose: () => void }) {
  const done = useDone()
  const [key] = useState(uuid)
  const [outcome, setOutcome] = useState('completed'), [reason, setReason] = useState(''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const lost = outcome === 'lost'
  const save = async () => {
    setBusy(true); setErr('')
    try { await commit('episode_close', { episode_id: episode.episode_id, outcome, reason: reason.trim() || null }, key); onClose(); done() }
    catch (x) { const ex = x as ApiError; setErr(ex.status === 0 ? 'Network error. Saving again is safe.' : ex.fullMessage) } finally { setBusy(false) }
  }
  return (
    <div>
      <h2>Complete or close treatment — {name}</h2>
      <Meta>{episode.title} · {episode.status} since {episode.started}</Meta>
      <label>How did it end?
        <select id="eoutcome" value={outcome} onChange={(e) => setOutcome(e.target.value)}>
          <option value="completed">Treatment completed</option><option value="lost">Patient lost (no longer pursuing)</option>
        </select>
      </label>
      <label>Reason <span className="meta" style={{ margin: 0 }}>{lost ? '(required)' : '(optional)'}</span>
        <input id="ereason" maxLength={200} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} placeholder={lost ? 'e.g. moved to another city' : 'e.g. final check done'} /></label>
      <Warn>{err}</Warn>
      <div className="actions"><Btn ghost onClick={onClose}>Cancel</Btn><button type="button" disabled={busy} onClick={save}>Save</button></div>
      <Meta>The patient will no longer count as "in treatment" in the dashboard, the at-risk lists or the agent's answers. Pending follow-ups stay open; close them separately.</Meta>
    </div>
  )
}
export function EpisodeCloseDialog(p: { episode: Episode | null; name: string; onClose: () => void }) {
  return <Dialog open={!!p.episode} onClose={p.onClose} label="Close treatment">{p.episode && <CloseForm episode={p.episode} name={p.name} onClose={p.onClose} />}</Dialog>
}
