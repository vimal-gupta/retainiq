import { useState } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { Dialog } from '../../components/Dialog'
import { useToast } from '../../components/Toast'
import { Btn, Meta, Warn } from '../../components/ui'
import { uuid } from '../../lib/format'
import type { ReminderPrep } from './types'

const CH_LABEL: Record<string, string> = { whatsapp: 'Open WhatsApp', sms: 'Open SMS', email: 'Open email', phone: 'Call' }

function ReminderForm({ id, prep, onClose }: { id: string | number; prep: ReminderPrep; onClose: () => void }) {
  const { refreshDash } = useApp()
  const [key] = useState(uuid)
  const phone = prep.channel === 'phone'
  const [msg, setMsg] = useState(prep.message || '')
  const [opened, setOpened] = useState(false)      // only offer "I sent it" after the link was opened
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const href = phone ? prep.url : (prep.url_prefix ?? '') + encodeURIComponent(msg)
  const sent = async () => {
    setBusy(true); setErr('')
    try {
      await api(`/api/reminders/${encodeURIComponent(String(id))}/sent`, { body: { key, channel: prep.channel, message: phone ? null : msg } })
      onClose(); refreshDash()
    } catch (x) { setErr((x as ApiError).message.replace(/^Network error\.$/, 'Network error. Saving again is safe.')) } finally { setBusy(false) }
  }
  return (
    <div>
      <h2>Remind {prep.patient_name}</h2>
      <Meta>{phone ? 'Preferred channel: phone call' : `Preferred channel: ${prep.channel}. You can edit the message before sending.`}</Meta>
      {!phone && <label>Message<textarea id="rmsg" rows={6} maxLength={1000} value={msg} onChange={(e) => setMsg(e.target.value)} /></label>}
      <Warn>{err}</Warn>
      <div className="actions" style={{ flexWrap: 'wrap' }}>
        <Btn ghost onClick={onClose}>Cancel</Btn>
        <a id="ropen" className="btnlink" target="_blank" rel="noopener noreferrer" href={href} onClick={() => setOpened(true)}>{CH_LABEL[prep.channel]}</a>
        <button id="rsent" type="button" disabled={!opened || busy} onClick={sent}>{phone ? 'I called' : 'I sent it'}</button>
      </div>
      <Meta>Nothing is sent by this app. Open the message in your own app, send it, then confirm here.</Meta>
    </div>
  )
}

/** Prepare a follow-up reminder: staff send it from their own app, then record it here. The caller decides the label ("Send reminder" / "Send again"). */
export function ReminderButton({ item, label }: { item: { reminder_id: string | number }; label: string }) {
  const toast = useToast()
  const [prep, setPrep] = useState<ReminderPrep | null>(null)
  const [busy, setBusy] = useState(false)
  const open = async () => {
    setBusy(true)
    try { setPrep(await api<ReminderPrep>(`/api/reminders/${encodeURIComponent(String(item.reminder_id))}/prepare`, { method: 'POST' })) }
    catch (x) { toast((x as ApiError).message) } finally { setBusy(false) }
  }
  return (
    <>
      <Btn ghost sm disabled={busy} onClick={open}>{busy ? 'Preparing…' : label}</Btn>
      <Dialog open={!!prep} onClose={() => setPrep(null)} label="Send reminder">{prep && <ReminderForm id={item.reminder_id} prep={prep} onClose={() => setPrep(null)} />}</Dialog>
    </>
  )
}
