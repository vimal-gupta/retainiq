import { useCallback, useEffect, useState } from 'react'
import { api, commit, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useToast } from '../../components/Toast'
import { Stethoscope } from 'lucide-react'
import { KBtn } from '../../components/kit'
import { Warn } from '../../components/ui'
import { SettingsCard, SUB } from './SettingsCard'
import type { TreatmentList } from './types'

const SOURCE: Record<string, string> = { standard: 'standard', default: 'standard', existing: 'in use', custom: 'added by you' }

export function TreatmentsCard() {
  const { tab, reloadTreatments } = useApp()
  const toast = useToast()
  const [list, setList] = useState<TreatmentList | null>(null)
  const [name, setName] = useState('')
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    try { setList(await api<TreatmentList>('/api/treatments?all=true')); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'settings') void load() }, [tab, load])

  const change = async (kind: 'treatment_add' | 'treatment_retire', n: string) => {
    setErr('')
    try {
      const j = await commit(kind, { name: n })
      toast(j.summary); setName(''); await load(); void reloadTreatments()
    } catch (e) { setErr(e instanceof ApiError ? (e.status === 0 ? 'Network error. Saving again is safe.' : e.fullMessage) : 'Network error. Saving again is safe.') }
  }
  const add = () => { const n = name.trim(); if (n) void change('treatment_add', n) }

  return (
    <SettingsCard id="trcard" icon={Stethoscope} title="Treatments" sub={list ? `${list.label} clinic · ${list.treatments.filter((t) => t.active).length} active` : undefined}
      help={<p>Forms offer only the active treatments. Retiring one hides it from new bookings; existing treatments keep it as history.</p>}>
      <div className="rows" id="treatlist">
        {list?.treatments.map((t) => (
          <div className="fu" key={t.id}>
            <div className="who"><span>{t.name}</span>{!t.active && <> <span className="sub2">(retired)</span></>}</div>
            <div className="act">
              <span className="sub2">{SOURCE[t.source ?? ''] ?? t.source}</span>
              <KBtn onClick={() => void change(t.active ? 'treatment_retire' : 'treatment_add', t.name)}>{t.active ? 'Retire' : 'Restore'}</KBtn>
            </div>
          </div>
        ))}
      </div>
      <div className={SUB + ' !flex-row items-end'}>
        <label className="min-w-0 flex-1">Add a treatment<input id="newtreat" maxLength={60} autoComplete="off" placeholder="e.g. Night guard" value={name}
          onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add() } }} /></label>
        <button id="addtreat" type="button" onClick={add}>Add</button>
      </div>
      <Warn>{err}</Warn>
    </SettingsCard>
  )
}
