import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { pickLabel, type PatientPick } from '../../lib/format'
import { Profile } from './Profile'

/** Find a patient (name search), then their profile. The profile also opens from lists, the agent's answers and #patient/<id>. */
export default function Patients() {
  const { profileId, openProfile } = useApp()
  const [q, setQ] = useState('')
  const [rows, setRows] = useState<PatientPick[] | null>(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    const v = q.trim()
    if (v.length < 2) { setRows(null); setErr(''); return }
    const ac = new AbortController()
    const t = setTimeout(() => {
      api<PatientPick[]>('/api/patients?q=' + encodeURIComponent(v), { signal: ac.signal })
        .then((r) => { setRows(r); setErr('') })
        .catch((e: Error) => { if (e.name !== 'AbortError') { setRows(null); setErr(e.message) } })
    }, 250)
    return () => { clearTimeout(t); ac.abort() }
  }, [q])

  return (
    <div className="scrollpanel" id="pp">
      <div className="wrap">
        <div className="card">
          <h2>Find a patient</h2>
          <input id="pfind" placeholder="Search by name…" autoComplete="off" value={q} onChange={(e) => setQ(e.target.value)} />
          <div id="pfres" className="opts">
            {err && <div className="err">{err}</div>}
            {rows && (rows.length
              ? rows.map((p) => <button key={p.patient_id} type="button" onClick={() => openProfile(p.patient_id)}>{pickLabel(p)}</button>)
              : <div className="empty">No patients found.</div>)}
          </div>
        </div>
        {profileId && <div className="wrap" id="profile"><Profile id={profileId} /></div>}
      </div>
    </div>
  )
}
