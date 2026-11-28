import { useCallback, useEffect, useState } from 'react'
import { api, commit, ApiError } from '../../api/client'
import { useApp, type Provider, type ProviderHours } from '../../app/AppContext'
import { useToast } from '../../components/Toast'
import { UserRound } from 'lucide-react'
import { KBtn } from '../../components/kit'
import { Warn } from '../../components/ui'
import { SettingsCard, SUB } from './SettingsCard'

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

/** One working block per day (what most clinics need); a lunch break is two blocks, set by the API. Shown as "Mon–Fri 09:00–17:00". */
export function summarizeHours(hours: ProviderHours[]): string {
  if (!hours.length) return 'No working hours set'
  const byDay = new Map<number, string[]>()
  for (const h of hours) byDay.set(h.weekday, [...(byDay.get(h.weekday) ?? []), `${h.start}–${h.end}`])
  const groups = new Map<string, number[]>()
  for (const [d, blocks] of [...byDay].sort((a, b) => a[0] - b[0])) groups.set(blocks.join(', '), [...(groups.get(blocks.join(', ')) ?? []), d])
  return [...groups].map(([blocks, days]) => {
    const run = days.every((d, i) => i === 0 || d === days[i - 1] + 1)
    return `${run && days.length > 1 ? `${DAYS[days[0]]}–${DAYS[days[days.length - 1]]}` : days.map((d) => DAYS[d]).join(', ')} ${blocks}`
  }).join(' · ')
}

export function ProvidersCard() {
  const { tab, reloadProviders } = useApp()
  const toast = useToast()
  const [list, setList] = useState<Provider[] | null>(null)
  const [name, setName] = useState(''), [role, setRole] = useState('dentist')
  const [days, setDays] = useState<boolean[]>([true, true, true, true, true, false, false])
  const [start, setStart] = useState('09:00'), [end, setEnd] = useState('17:00')
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    try { setList(await api<Provider[]>('/api/providers?all=true')); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'settings') void load() }, [tab, load])

  const run = async (kind: string, fields: Record<string, unknown>) => {
    setErr('')
    try {
      const j = await commit(kind, fields)
      toast(j.summary); await load(); void reloadProviders(); return true
    } catch (e) { setErr(e instanceof ApiError && e.status !== 0 ? e.fullMessage : 'Network error. Saving again is safe.'); return false }
  }
  const add = async () => {
    const n = name.trim()
    if (!n) return
    const hours = days.flatMap((on, weekday) => (on ? [{ weekday, start, end }] : []))
    if (await run('provider_add', { display_name: n, role: role.trim() || 'dentist', hours })) setName('')
  }

  return (
    <SettingsCard id="provcard" icon={UserRound} title="Providers" sub="The people who see patients"
      help={<><p>Bookings can name a provider; the dashboard then shows today's schedule and how full it is.</p><p>Hours are clinic time. Retiring a provider keeps their past appointments and removes them from new bookings.</p></>}>
      <div className="rows" id="provlist">
        {list?.length === 0 && <div className="empty">No providers yet. Bookings work without them.</div>}
        {list?.map((p) => (
          <div className="fu" key={p.provider_id}>
            <div className="who"><span>{p.display_name}</span>{!p.active && <> <span className="sub2">(retired)</span></>}
              <div className="sub2">{p.role} · {summarizeHours(p.hours)}</div></div>
            <div className="act">
              <KBtn onClick={() => void run('provider_active', { provider_id: p.provider_id, active: !p.active })}>{p.active ? 'Retire' : 'Restore'}</KBtn>
            </div>
          </div>
        ))}
      </div>
      <div className={SUB}>
      <b className="text-[13px]">Add a provider</b>
      <div className="row">
        <label>Name<input id="provname" maxLength={100} autoComplete="off" placeholder="e.g. Dr Anita Rao" value={name} onChange={(e) => setName(e.target.value)} /></label>
        <label>Role<input id="provrole" maxLength={40} autoComplete="off" value={role} onChange={(e) => setRole(e.target.value)} /></label>
      </div>
      <div className="row">
        <label>From<input type="time" id="provstart" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label>To<input type="time" id="provend" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
      </div>
      <div className="daypick" role="group" aria-label="Working days">
        {DAYS.map((d, i) => (
          <label key={d} className="check"><input type="checkbox" checked={days[i]} onChange={(e) => setDays((v) => v.map((x, j) => (j === i ? e.target.checked : x)))} />{d}</label>
        ))}
      </div>
      <div className="actions"><button id="addprov" type="button" onClick={() => void add()}>Add provider</button></div>
      </div>
      <Warn>{err}</Warn>
    </SettingsCard>
  )
}
