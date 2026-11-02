import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Badge, Empty, Seg, Warn } from '../../components/ui'
import { uuid } from '../../lib/format'
import type { HandoffReason, InboxItem, Thread } from './types'

const POLL_MS = 30_000
const KIND_LABEL: Record<string, string> = { image: 'Photo', document: 'Document', audio: 'Voice message', video: 'Video', location: 'Location', interactive: 'Reply', unknown: 'Message' }
const STATUS_LABEL: Record<string, string> = { queued: 'Sending…', sent: 'Sent', delivered: 'Delivered', read: 'Read', failed: 'Not delivered' }

const HANDOFF_LABEL: Record<HandoffReason, string> = {
  opt_out: 'May be asking to opt out. Check, then record consent on the profile.', wants_human: 'Asked for a person.', clinical: 'Mentions a symptom or medical issue.',
  complaint: 'Sounds unhappy.', unsupported: 'Needs a person to answer.', turn_limit: 'Long exchange.', unavailable: 'The assistant was unavailable.', error: 'The assistant could not handle it.',
}

const INTENT_LABEL: Record<string, string> = {
  hours: 'Opening hours', location: 'Location', booking: 'Booking', treatment_info: 'Treatment question', thanks: 'Thanks',
  wants_human: 'Wants a person', clinical: 'Medical or symptom', complaint: 'Complaint', other: 'Something else',
}

const when = (iso: string) => {
  const d = new Date(iso), now = new Date()
  return d.toDateString() === now.toDateString() ? d.toLocaleTimeString('en', { hour: 'numeric', minute: '2-digit' }) : d.toLocaleDateString('en', { day: 'numeric', month: 'short' })
}
const preview = (i: InboxItem) => (i.last.text ?? KIND_LABEL[i.last.kind] ?? 'Message')

export default function Inbox() {
  const { tab, openProfile } = useApp()
  const { can } = useSession()
  const [status, setStatus] = useState<'Open' | 'Closed'>('Open')
  const [items, setItems] = useState<InboxItem[] | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [thread, setThread] = useState<Thread | null>(null)
  const [draft, setDraft] = useState('')
  const [err, setErr] = useState(''), [listErr, setListErr] = useState(''), [busy, setBusy] = useState(false)
  const key = useRef(uuid())       // one id per message being written: a retry or a double click cannot send it twice
  const bottom = useRef<HTMLDivElement>(null)

  const loadList = useCallback(async () => {
    try { setItems(await api<InboxItem[]>('/api/inbox?status=' + status.toLowerCase())); setListErr('') } catch (e) { setListErr((e as Error).message) }
  }, [status])
  const loadThread = useCallback(async (id: string) => {
    try { setThread(await api<Thread>('/api/conversations/' + id)); setErr(''); void api('/api/conversations/' + id + '/read', { method: 'POST' }).then(loadList).catch(() => {}) }
    catch (e) { setErr((e as Error).message) }
  }, [loadList])

  useEffect(() => { if (tab !== 'inbox') return; void loadList(); const t = setInterval(() => void loadList(), POLL_MS); return () => clearInterval(t) }, [tab, loadList])
  useEffect(() => { if (selected && tab === 'inbox') void loadThread(selected) }, [selected, tab, loadThread])
  useEffect(() => { bottom.current?.scrollIntoView?.({ block: 'end' }) }, [thread?.messages.length])

  const choose = (id: string) => { setSelected(id); setThread(null); setDraft(''); key.current = uuid() }
  const send = async (e: FormEvent) => {
    e.preventDefault()
    if (!selected || !draft.trim()) return
    setBusy(true); setErr('')
    try {
      await api(`/api/conversations/${selected}/reply`, { body: { key: key.current, text: draft.trim() } })
      setDraft(''); key.current = uuid(); await loadThread(selected)
    } catch (x) { setErr(x instanceof ApiError ? x.message : 'Something went wrong.'); if (selected) void loadThread(selected) } finally { setBusy(false) }
  }
  const setClosed = async (closed: boolean) => {
    if (!selected) return
    try { await api(`/api/conversations/${selected}/closed`, { body: { closed } }); setSelected(null); setThread(null); await loadList() } catch (x) { setErr((x as Error).message) }
  }
  const setHandler = async (handler: 'agent' | 'human') => {
    if (!selected) return
    try { await api(`/api/conversations/${selected}/handler`, { body: { handler } }); await loadThread(selected); await loadList() } catch (x) { setErr((x as Error).message) }
  }
  const review = async (messageId: string, intent: string) => {
    if (!selected || !intent) return
    try { await api(`/api/conversations/${selected}/messages/${messageId}/intent`, { body: { intent } }); await loadThread(selected) } catch (x) { setErr((x as Error).message) }
  }
  const canReply = thread?.window_open && thread.consent_status !== 'revoked' && can('messages.reply')

  return (
    <div className={'inbox' + (selected ? ' has-selection' : '')}>
      <aside className="inboxlist" aria-label="Conversations">
        <div className="inboxhead"><h1>Inbox</h1><Seg label="Show" options={['Open', 'Closed']} value={status} onChange={(v) => { setStatus(v as 'Open' | 'Closed'); setSelected(null); setThread(null) }} idPrefix="inbox-" /></div>
        <Warn>{listErr}</Warn>
        <ul id="inboxitems">
          {items?.map((i) => (
            <li key={i.conversation_id}>
              <button type="button" className={'convo' + (i.conversation_id === selected ? ' on' : '') + (i.unread ? ' unread' : '')} onClick={() => choose(i.conversation_id)}>
                <span className="top"><b>{i.party.name}</b><span className="sub2">{when(i.last.at)}</span></span>
                <span className="snip">{i.last.direction === 'outbound' ? 'You: ' : ''}{preview(i)}</span>
                <span className="tags">
                  {i.party.kind === 'lead' && <Badge cls="unknown">New enquiry</Badge>}
                  {i.needs_reply && <Badge cls="high">{i.handoff_reason ? 'Needs a person' : 'Needs reply'}</Badge>}
                  {i.handler === 'agent' && <Badge cls="unknown">Assistant</Badge>}
                  {i.needs_reply && !i.window_open && <Badge cls="revoked">Window closed</Badge>}
                </span>
              </button>
            </li>
          ))}
        </ul>
        {items && !items.length && <Empty>{status === 'Open' ? 'No open conversations. Patient messages on your WhatsApp number appear here.' : 'No closed conversations.'}</Empty>}
      </aside>
      <section className="inboxthread" aria-label="Conversation">
        {!selected && <Empty>Choose a conversation.</Empty>}
        {selected && !thread && !err && <Empty>Loading…</Empty>}
        {thread && (
          <>
            <header className="threadhead">
              <button type="button" className="ghost sm backbtn" onClick={() => { setSelected(null); setThread(null) }}>← Back</button>
              <div><b>{thread.party.name}</b><div className="sub2">{thread.party.kind === 'lead' ? 'New enquiry (not yet a patient)' : 'Patient'} · WhatsApp</div></div>
              <div className="actions">
                {can('messages.reply') && thread.status === 'open' && (thread.handler === 'agent'
                  ? <button type="button" className="ghost sm" onClick={() => void setHandler('human')}>Take over</button>
                  : thread.consent_status !== 'revoked' && <button type="button" className="ghost sm" onClick={() => void setHandler('agent')}>Hand back to assistant</button>)}
                {thread.party.kind === 'patient' && <button type="button" className="ghost sm" onClick={() => openProfile(thread.party.id)}>Profile</button>}
                <button type="button" className="ghost sm" onClick={() => void setClosed(thread.status === 'open')}>{thread.status === 'open' ? 'Close' : 'Reopen'}</button>
              </div>
            </header>
            <div className="bubbles" id="threadlog">
              {thread.messages.map((m) => (
                <div key={m.message_id} className={'bubble ' + m.direction}>
                  <div className="btext">{m.text ?? `[${KIND_LABEL[m.kind] ?? 'Message'}: open it in WhatsApp]`}</div>
                  {m.direction === 'inbound' && m.intent && (
                    <div className="bmeta intent">
                      Assistant read this as <b>{INTENT_LABEL[m.intent] ?? m.intent}</b>
                      {m.intent_reviewed
                        ? <> · {m.intent_reviewed === m.intent ? 'confirmed' : 'corrected to ' + (INTENT_LABEL[m.intent_reviewed] ?? m.intent_reviewed)}</>
                        : null}
                      {can('messages.reply') && (
                        <> · <button type="button" className="ghost sm" onClick={() => void review(m.message_id, m.intent!)}>Right</button>
                        {' '}<label className="sr-label" htmlFor={'fix-' + m.message_id}>Correct reading</label>
                        <select id={'fix-' + m.message_id} value="" onChange={(e) => void review(m.message_id, e.target.value)}>
                          <option value="">Not right…</option>
                          {Object.entries(INTENT_LABEL).filter(([k]) => k !== m.intent).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                        </select></>
                      )}
                    </div>
                  )}
                  <div className="bmeta">{when(m.at)}{m.by === 'agent' && ' · Assistant'}{m.direction === 'outbound' && <> · <span className={m.status === 'failed' ? 'err' : ''}>{STATUS_LABEL[m.status] ?? m.status}</span></>}</div>
                </div>
              ))}
              <div ref={bottom} />
            </div>
            {thread.handler === 'agent' && <div className="meta">The assistant answers hours, location and booking questions here and hands anything else to you. Reply yourself to take over.</div>}
            {thread.handoff_reason && <Warn>{'Handed to you: ' + HANDOFF_LABEL[thread.handoff_reason]}</Warn>}
            {thread.consent_status === 'revoked' && <Warn>This patient has asked not to be contacted. Do not reply.</Warn>}
            {thread.consent_status !== 'revoked' && !thread.window_open && <div className="warn">WhatsApp only allows a reply within 24 hours of the patient's last message. Contact them from your own WhatsApp.</div>}
            {can('messages.reply') && (
              <form className="composer" onSubmit={send}>
                <label className="sr-label" htmlFor="replytext">Reply</label>
                <textarea id="replytext" rows={2} maxLength={1000} placeholder={canReply ? 'Write a reply…' : 'Replying is not available'} disabled={!canReply || busy} value={draft} onChange={(e) => setDraft(e.target.value)} />
                <button id="replysend" type="submit" disabled={!canReply || busy || !draft.trim()}>Send</button>
              </form>
            )}
            {thread.window_until && thread.window_open && <div className="meta">You can reply until {new Date(thread.window_until).toLocaleString('en', { weekday: 'short', hour: 'numeric', minute: '2-digit' })}. Nothing is sent without you pressing Send.</div>}
          </>
        )}
        <Warn>{err}</Warn>
      </section>
    </div>
  )
}
