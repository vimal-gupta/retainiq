import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react'
import { api } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Badge, Btn, Empty, Meta, Warn } from '../../components/ui'
import { rupees } from '../../lib/format'
import { DoneButton, OutcomeButton } from '../actions'
import { ConsentDialog, EpisodeCloseDialog, OPEN_EP, StageDialog } from './ProfileDialogs'
import type { Episode, Profile as ProfileData } from './types'

const Section = ({ title, children }: { title: string; children: ReactNode }) => <div className="card"><h2>{title}</h2>{children}</div>
const Item = ({ left, right }: { left: ReactNode; right: ReactNode }) => <div className="item"><span>{left}</span><span>{right}</span></div>

export function Profile({ id }: { id: string }) {
  const { profileNonce, setClinicToday, startEntry } = useApp()
  const { can } = useSession()
  const [data, setData] = useState<ProfileData | null>(null)
  const [err, setErr] = useState('')
  const [consentOpen, setConsentOpen] = useState(false)
  const [stageEp, setStageEp] = useState<Episode | null>(null)
  const [closeEp, setCloseEp] = useState<Episode | null>(null)
  const top = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const ac = new AbortController()
    setData(null); setErr('')
    api<ProfileData>('/api/patients/' + encodeURIComponent(id), { signal: ac.signal })
      .then((j) => { setData(j); setClinicToday(j.today); top.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }) })
      .catch((e: Error) => { if (e.name !== 'AbortError') setErr(e.message) })
    return () => ac.abort()
  }, [id, profileNonce, setClinicToday])

  if (err) return <div className="msg err" ref={top}>{err}</div>
  if (!data) return <div className="msg" ref={top}>Loading…</div>
  const { patient: P, consent, health: h } = data
  const name = P.name || '(no name)'
  const pend = data.reminders.filter((r) => r.status === 'pending')
  const ref = { patient_id: P.patient_id, name: P.name || '' }
  const manage = can('treatment.manage')
  return (
    <>
      <div ref={top} />
      <div className="card">
        <p className="big">{name}</p>
        <div className="sub2">{[P.age != null ? P.age + ' yrs' : null, P.date_of_birth ? 'DOB ' + P.date_of_birth : null, 'registered ' + P.registered].filter(Boolean).join(' · ')}</div>
        <div>
          {P.phone && <a href={'tel:' + P.phone.replace(/[^+\d]/g, '')}>{P.phone}</a>}
          {P.email && <>{' · '}<a href={'mailto:' + P.email}>{P.email}</a></>}
          {' · prefers ' + P.preferred_channel}
        </div>
        <div>
          Consent: <Badge cls={consent.status}>{consent.status}</Badge>{consent.date ? ` since ${consent.date}` : ''}{consent.source ? ` (${consent.source})` : ''}
          {can('consent.update') && <Btn ghost sm style={{ marginLeft: 8 }} onClick={() => setConsentOpen(true)}>Update consent</Btn>}
        </div>
        {consent.status !== 'granted' && <Warn>Do not send reminders or offers without consent.</Warn>}
        {(manage || can('entry.create')) && (
          <div className="actions">
            {manage && <Btn ghost onClick={() => startEntry('episode', ref)}>Start treatment</Btn>}
            {can('entry.create') && <>
              <Btn ghost onClick={() => startEntry('visit', ref)}>Record visit</Btn>
              <Btn ghost onClick={() => startEntry('followup', ref)}>Add follow-up</Btn>
              <Btn onClick={() => startEntry('appointment', ref)}>Book appointment</Btn>
            </>}
          </div>
        )}
      </div>

      {h && (
        <Section title="Retention health">
          <div className="stats">
            <div className="stat"><small>Lapse risk</small><Badge cls={h.lapse_risk_v1}>{h.lapse_risk_v1}</Badge></div>
            <div className="stat"><small>Value tier</small><b>{h.value_tier_v1}</b></div>
            <div className="stat"><small>Last visit</small><b>{h.last_visit_date || 'none'}</b></div>
            <div className="stat"><small>Days since visit</small><b>{h.days_since_last_visit == null ? '—' : String(h.days_since_last_visit)}</b></div>
            <div className="stat"><small>Lifetime revenue</small><b>{rupees(h.lifetime_revenue_paise)}</b></div>
            <div className="stat"><small>In treatment</small><b>{h.has_open_episode ? 'Yes' : 'No'}</b></div>
          </div>
          <Meta>Measured as of {h.as_of}.</Meta>
        </Section>
      )}

      <Section title="Upcoming">
        {data.upcoming_visits.length === 0 ? <Empty>No upcoming appointments.</Empty> : (
          <div className="list">{data.upcoming_visits.map((v) => (
            <Item key={v.visit_id} left={`${v.date}${v.time ? ' ' + v.time : ''} · ${v.treatment || v.title}`}
              right={<><Badge cls="unknown">scheduled</Badge>{' '}<OutcomeButton visit={{ ...v, patient_id: P.patient_id }} name={name} from="profile" label="Cancel…" /></>} />
          ))}</div>
        )}
        {pend.length > 0 && <>
          <h2>Reminders</h2>
          <div className="list">{pend.map((r) => (
            <Item key={r.reminder_id} left={r.title}
              right={<>{r.overdue ? <Badge cls="overdue">overdue</Badge> : <span className="sub2">due {r.due_date}</span>}
                {r.type === 'follow_up' && <>{' '}<DoneButton item={r} name={name} from="profile" patientId={P.patient_id} /></>}</>} />
          ))}</div>
        </>}
      </Section>

      <Section title="Visit history">
        {data.past_visits.length === 0 ? <Empty>No past visits.</Empty> : (
          <div className="list">{data.past_visits.map((v) => (
            <Item key={v.visit_id} left={`${v.date} · ${v.treatment || v.title}`}
              right={<><Badge cls={v.stale ? 'cancelled' : v.status}>{v.stale ? 'not updated' : v.status}</Badge>
                {v.revenue_paise ? ' ' + rupees(v.revenue_paise) : ''}
                {v.stale && <>{' '}<OutcomeButton visit={{ ...v, patient_id: P.patient_id }} name={name} from="profile" /></>}</>} />
          ))}</div>
        )}
      </Section>

      <Section title="Treatment episodes">
        {data.episodes.length === 0 ? <Empty>No episodes.</Empty> : (
          <div className="list">{data.episodes.map((e) => (
            <Item key={e.episode_id} left={e.title + (e.next_follow_up ? ` · follow-up ${e.next_follow_up}` : '')}
              right={<Fragment>
                <span className="sub2">{e.closed ? `${e.status} · ${e.started} → ${e.closed}` : `${e.status} · since ${e.started}`}</span>
                {manage && ['enquiry', 'contacted', 'booked'].includes(e.status) && <Btn ghost sm style={{ marginLeft: 8 }} onClick={() => setStageEp(e)}>Stage…</Btn>}
                {manage && OPEN_EP.includes(e.status) && <Btn ghost sm style={{ marginLeft: 8 }} onClick={() => setCloseEp(e)}>Complete…</Btn>}
              </Fragment>} />
          ))}</div>
        )}
      </Section>

      {consent.history.length > 0 && (
        <Section title="Consent history">
          <div className="list">{consent.history.map((c, i) => <Item key={i} left={`${c.date} · ${c.channel}`} right={<span className="sub2">{c.status} via {c.source}</span>} />)}</div>
        </Section>
      )}
      {P.notes && <Section title="Notes"><div>{P.notes}</div></Section>}{/* text only: notes are untrusted */}

      <ConsentDialog open={consentOpen} onClose={() => setConsentOpen(false)} patientId={P.patient_id} name={name} current={consent.status} />
      <StageDialog episode={stageEp} name={name} onClose={() => setStageEp(null)} />
      <EpisodeCloseDialog episode={closeEp} name={name} onClose={() => setCloseEp(null)} />
    </>
  )
}
