import { AlertTriangle, CalendarClock, Check, CheckCheck, Clock, Inbox as InboxIcon, MessageCircle, Reply, Send } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Avatar, CardHead, KBadge, KBtn, KCard, KTabs, cx, type Tone } from '../../components/kit'
import { uuid } from '../../lib/format'
import type { InboxItem } from '../inbox/types'

const POLL_MS = 30_000
const KIND: Record<string, string> = { image: 'Photo', document: 'Document', audio: 'Voice message', video: 'Video', location: 'Location', interactive: 'Reply', unknown: 'Message' }
const CAT_TONE: Record<string, Tone> = { recall: 'accent', post_care: 'info', review: 'warn', other: 'neutral' }

export const ago = (iso: string, now = Date.now()) => {
  const m = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60000))
  return m < 1 ? 'now' : m < 60 ? `${m} min` : m < 1440 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} d`
}

/** The mockup's messaging queue, backed by the real inbox: patients waiting on the team, with quick reply, reschedule and mark done. */
export function MessagingQueue() {
  const { tab, setTab, startEntry, openProfile, dashRefresh } = useApp()
  const { can } = useSession()
  const [items, setItems] = useState<InboxItem[] | null>(null)
  const [tabId, setTabId] = useState('all')
  const [replying, setReplying] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [sent, setSent] = useState<Record<string, boolean>>({})
  const [err, setErr] = useState('')
  const key = useRef(uuid())

  const load = useCallback(async () => { try { setItems(await api<InboxItem[]>('/api/inbox')); setErr('') } catch (e) { setErr((e as Error).message) } }, [])
  useEffect(() => { if (tab !== 'dash') return; void load(); const t = setInterval(() => void load(), POLL_MS); return () => clearInterval(t) }, [tab, load, dashRefresh])

  const open = items ?? []
  const counts = {
    all: open.length, action: open.filter((m) => m.needs_reply).length,
    recall: open.filter((m) => m.campaign?.category === 'recall').length, post: open.filter((m) => m.campaign?.category === 'post_care').length,
  }
  const rows = open.filter((m) => tabId === 'all' || (tabId === 'action' ? m.needs_reply : tabId === 'recall' ? m.campaign?.category === 'recall' : m.campaign?.category === 'post_care'))

  const send = async (m: InboxItem) => {
    if (!draft.trim()) return
    setErr('')
    try { await api(`/api/conversations/${m.conversation_id}/reply`, { body: { key: key.current, text: draft.trim() } }); setSent({ ...sent, [m.conversation_id]: true }); setReplying(null); setDraft(''); key.current = uuid(); void load() }
    catch (e) { setErr(e instanceof ApiError ? e.message : 'Something went wrong.') }
  }
  const done = async (m: InboxItem) => { try { await api(`/api/conversations/${m.conversation_id}/closed`, { body: { closed: true } }); void load() } catch (e) { setErr((e as Error).message) } }

  return (
    <KCard className="min-w-0" id="msgqueue">
      <CardHead icon={InboxIcon} title="Messaging queue" sub="Patients waiting on your team" right={<KBadge tone={counts.action ? 'bad' : 'good'} icon={counts.action ? AlertTriangle : CheckCheck}>{counts.action} need action</KBadge>} />
      <KTabs label="Message filters" value={tabId} onChange={setTabId} tabs={[
        { id: 'all', label: 'All Messages', count: counts.all }, { id: 'action', label: 'Requires Action', count: counts.action },
        { id: 'recall', label: 'Automated Recalls', count: counts.recall }, { id: 'post', label: 'Post-Care Check-ins', count: counts.post }]} />
      <ul className="divide-y divide-border" role="tabpanel">
        {items && rows.length === 0 && (
          <li className="flex flex-col items-center gap-2 px-4 py-12 text-muted"><CheckCheck size={22} aria-hidden="true" /><span className="text-sm font-semibold">{tabId === 'all' ? 'Queue clear' : 'Nothing here'}</span>
            {tabId === 'all' && <span className="text-xs">Patient messages on your WhatsApp number appear here.</span>}</li>
        )}
        {rows.map((m) => {
          const lead = m.party.kind === 'lead'
          return (
            <li key={m.conversation_id} className="relative px-4 py-3.5">
              {m.needs_reply && <span className="absolute inset-y-3 left-0 w-0.5 rounded-r bg-bad" aria-hidden="true" />}
              <div className="flex gap-3">
                <Avatar name={m.party.name} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <button type="button" disabled={lead} onClick={() => openProfile(m.party.id)}
                      className={cx('!min-h-0 !border-0 !bg-transparent !p-0 text-left !text-[14px] !text-fg', m.unread ? '!font-bold' : '!font-semibold', lead ? 'cursor-default' : 'hover:underline')}>{m.party.name}</button>
                    <KBadge tone="wa" icon={MessageCircle}>WhatsApp</KBadge>
                    {lead && <KBadge tone="warn">New enquiry</KBadge>}
                    {m.campaign && <KBadge tone={CAT_TONE[m.campaign.category]}>{m.campaign.name}</KBadge>}
                    <span className="ml-auto flex items-center gap-1 text-xs tabular-nums text-muted"><Clock size={11} aria-hidden="true" />{ago(m.last.at)}</span>
                  </div>
                  <p className={cx('mt-1 line-clamp-2 text-[13px]', m.unread ? 'text-fg' : 'text-muted')}>{m.last.direction === 'outbound' ? 'You: ' : ''}{m.last.text ?? `[${KIND[m.last.kind] ?? 'Message'}]`}</p>
                  {sent[m.conversation_id] && <p className="mt-1.5 flex items-center gap-1 text-xs font-semibold text-good"><Check size={12} aria-hidden="true" />Reply sent via WhatsApp</p>}
                  <div className="mt-2.5 flex flex-wrap gap-1.5">
                    {can('messages.reply') && <KBtn variant="primary" icon={Reply} disabled={!m.window_open || m.consent_status === 'revoked'} title={m.window_open ? undefined : 'More than 24 hours since the patient wrote'}
                      onClick={() => { setReplying(replying === m.conversation_id ? null : m.conversation_id); setDraft(''); key.current = uuid() }}>Reply</KBtn>}
                    {can('entry.create') && !lead && <KBtn variant="outline" icon={CalendarClock} onClick={() => startEntry('appointment', { patient_id: m.party.id, name: m.party.name })}>Reschedule</KBtn>}
                    {can('messages.reply') && <KBtn icon={CheckCheck} onClick={() => void done(m)}>Mark Done</KBtn>}
                  </div>
                  {replying === m.conversation_id && (
                    <form className="mt-2.5 flex gap-2" onSubmit={(e) => { e.preventDefault(); void send(m) }}>
                      <label className="sr-only" htmlFor={'qr-' + m.conversation_id}>Reply to {m.party.name}</label>
                      <input id={'qr-' + m.conversation_id} autoFocus maxLength={1000} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={`Message ${m.party.name.split(' ')[0]}…`}
                        className="!min-h-0 min-w-0 flex-1 !rounded-md !px-2.5 !py-1.5 !text-[13px]" />
                      <KBtn variant="primary" icon={Send} type="submit">Send</KBtn>
                    </form>
                  )}
                </div>
              </div>
            </li>
          )
        })}
      </ul>
      {err && <p className="px-4 pb-3 text-[13px] text-warn" role="alert">{err}</p>}
      <div className="flex justify-end border-t border-border px-4 py-2.5"><KBtn variant="outline" onClick={() => setTab('inbox')}>Open full inbox</KBtn></div>
    </KCard>
  )
}
