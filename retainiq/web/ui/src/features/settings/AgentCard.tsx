import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useToast } from '../../components/Toast'
import { Meta, Warn } from '../../components/ui'
import type { TreatmentList } from './types'

interface AgentSettings { enabled: boolean; hours_text: string | null; address_text: string | null; maps_url: string | null; booking_url: string | null; available: boolean }

interface Insights { days: number; predictions: number; reviewed: number; correct: number; accuracy: number | null; suggestions: { treatment_id: number; treatment: string; topic: string; asked: number; last_asked: string }[] }
interface Faq { treatment_id: number; treatment: string; topic: string; answer: string }
const TOPICS: Record<string, string> = { about: 'What it is', price: 'Price', duration: 'How long it takes', sessions: 'Number of sessions', comfort: 'Comfort', downtime: 'Downtime', preparation: 'Preparing for it', aftercare: 'Aftercare' }

/** The WhatsApp assistant: off until the clinic turns it on. It only ever sends fixed sentences built from the facts written here. */
export function AgentCard() {
  const { tab } = useApp()
  const toast = useToast()
  const [cfg, setCfg] = useState<AgentSettings | null>(null)
  const [enabled, setEnabled] = useState(false)
  const [hours, setHours] = useState(''), [address, setAddress] = useState(''), [maps, setMaps] = useState(''), [booking, setBooking] = useState('')
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const [insights, setInsights] = useState<Insights | null>(null)
  const [faq, setFaq] = useState<Faq[]>([]), [treatments, setTreatments] = useState<TreatmentList['treatments']>([])
  const [ftreat, setFtreat] = useState(''), [ftopic, setFtopic] = useState('price'), [fanswer, setFanswer] = useState('')

  const load = useCallback(async () => {
    try {
      const c = await api<AgentSettings>('/api/channels/agent')
      setInsights(await api<Insights>('/api/channels/agent/insights'))
      setFaq(await api<Faq[]>('/api/channels/agent/faq')); setTreatments((await api<TreatmentList>('/api/treatments')).treatments)
      setCfg(c); setEnabled(c.enabled); setHours(c.hours_text ?? ''); setAddress(c.address_text ?? ''); setMaps(c.maps_url ?? ''); setBooking(c.booking_url ?? ''); setErr('')
    } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'settings') void load() }, [tab, load])

  const save = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      await api('/api/channels/agent', { method: 'PUT', body: { enabled, hours_text: hours, address_text: address, maps_url: maps, booking_url: booking } })
      toast(enabled ? 'Assistant saved and on.' : 'Assistant saved and off.'); await load()
    } catch (x) { setErr(x instanceof ApiError ? x.fullMessage : 'Something went wrong.') } finally { setBusy(false) }
  }

  const saveFaq = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try { await api('/api/channels/agent/faq', { method: 'PUT', body: { treatment_id: Number(ftreat), topic: ftopic, answer: fanswer } }); setFanswer(''); toast('Answer saved.'); await load() }
    catch (x) { setErr(x instanceof ApiError ? x.fullMessage : 'Something went wrong.') } finally { setBusy(false) }
  }
  const removeFaq = async (f: Faq) => {
    try { await api(`/api/channels/agent/faq/${f.treatment_id}/${f.topic}`, { method: 'DELETE' }); await load() } catch (x) { setErr((x as Error).message) }
  }

  return (
    <div className="card" id="agentcard">
      <h2>WhatsApp assistant</h2>
      <Meta>Answers new WhatsApp conversations about opening hours, location, booking and your treatments, using only what you write below. Symptoms, complaints, opt-outs, photos and anything it is unsure of go to your Inbox for a person. Replying yourself takes a conversation over.</Meta>
      {cfg && !cfg.available && <Warn>The assistant is not available on this server.</Warn>}
      <form onSubmit={save} className="sub" id="agentform">
        <label className="check"><input id="ag-enabled" type="checkbox" checked={enabled} disabled={cfg?.available === false} onChange={(e) => setEnabled(e.target.checked)} /> Turn the assistant on for new conversations</label>
        <div className="row">
          <label>Opening hours<input id="ag-hours" maxLength={200} value={hours} onChange={(e) => setHours(e.target.value)} placeholder="Mon-Sat 9am-7pm, closed Sunday" /></label>
          <label>Address<input id="ag-address" maxLength={300} value={address} onChange={(e) => setAddress(e.target.value)} /></label>
        </div>
        <div className="row">
          <label>Map link (https)<input id="ag-maps" maxLength={300} value={maps} onChange={(e) => setMaps(e.target.value)} /></label>
          <label>Booking link (https)<input id="ag-booking" maxLength={300} value={booking} onChange={(e) => setBooking(e.target.value)} /></label>
        </div>
        <div className="actions"><button id="ag-save" type="submit" disabled={busy || cfg === null}>Save</button></div>
      </form>
      <form onSubmit={saveFaq} className="sub" id="faqform">
        <b>Treatment answers</b>
        <Meta>Write what the assistant may tell patients about a treatment. It sends your words exactly as written and never adds advice. Questions about a patient's own skin, safety, side effects or reactions always go to your team.</Meta>
        <div className="row">
          <label>Treatment<select id="faq-treatment" value={ftreat} onChange={(e) => setFtreat(e.target.value)}><option value="">Choose…</option>{treatments.filter((t) => t.active).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label>
          <label>Topic<select id="faq-topic" value={ftopic} onChange={(e) => setFtopic(e.target.value)}>{Object.entries(TOPICS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        </div>
        <label>Answer<textarea id="faq-answer" rows={2} maxLength={400} value={fanswer} onChange={(e) => setFanswer(e.target.value)} placeholder="Usually 6 sessions, 4 to 6 weeks apart." /></label>
        <div className="actions"><button id="faq-save" type="submit" disabled={busy || !ftreat || !fanswer.trim()}>Save answer</button></div>
      </form>
      {insights && insights.suggestions.length > 0 && (
        <div className="sub" id="faqsuggest">
          <b>Often asked, no answer yet</b>
          <Meta>From your patients' messages in the last {insights.days} days, counted by person. Pick one to write its answer.</Meta>
          <div className="rows">
            {insights.suggestions.map((g) => (
              <div className="fu" key={g.treatment_id + g.topic}>
                <div className="who"><b>{g.treatment}</b> · {TOPICS[g.topic] ?? g.topic}<div className="sub2">{g.asked} {g.asked === 1 ? 'person' : 'people'} · last {g.last_asked}</div></div>
                <div className="act"><button type="button" className="ghost sm" onClick={() => { setFtreat(String(g.treatment_id)); setFtopic(g.topic); document.getElementById('faq-answer')?.focus() }}>Write answer</button></div>
              </div>
            ))}
          </div>
        </div>
      )}
      <div className="rows" id="faqlist">
        {faq.map((f) => (
          <div className="fu" key={f.treatment_id + f.topic}>
            <div className="who"><b>{f.treatment}</b> · {TOPICS[f.topic] ?? f.topic}<div className="sub2">{f.answer}</div></div>
            <div className="act"><button type="button" className="ghost sm" onClick={() => void removeFaq(f)}>Remove</button></div>
          </div>
        ))}
      </div>
      {insights && insights.predictions > 0 && (
        <Meta>The assistant read {insights.predictions} messages in {insights.days} days. {insights.reviewed
          ? `Your team reviewed ${insights.reviewed}; ${Math.round(100 * (insights.accuracy ?? 0))}% were right.`
          : 'Open a conversation and mark each reading Right or Not right to see how well it does.'}</Meta>
      )}
      <Warn>{err}</Warn>
      <Meta>A question the assistant has no fact for is handed to a person. Turning it off returns every conversation to your team at once.</Meta>
    </div>
  )
}
