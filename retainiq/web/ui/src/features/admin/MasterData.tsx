// Platform admin console: master data only; no clinic data is reachable with a platform-admin session.
import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { useConfirm, usePromptText } from '../../components/ConfirmDialog'
import { TempPasswordDialog } from '../../components/TempPasswordDialog'
import { useToast } from '../../components/Toast'
import { Empty, Meta } from '../../components/ui'
import type { AdminClinic, AuditEntry, Category, CountResult, OnboardResult, Overview } from './types'

function CategoryBlock({ k, act }: { k: Category; act: (path: string, body: unknown, ok: string | ((j: CountResult) => string)) => void }) {
  const promptText = usePromptText()
  const [name, setName] = useState('')
  const add = () => { const n = name.trim(); if (n) { act('/api/admin/master-treatments', { category: k.key, name: n }, (j) => `Added; offered to ${j.clinics_updated} clinic(s).`); setName('') } }
  const rename = async (t: string) => {
    const nn = await promptText({ message: `Rename "${t}" for every clinic that uses it to:`, initial: t, confirmLabel: 'Rename' })
    if (nn && nn.trim() && nn.trim() !== t)
      act('/api/admin/master-treatments/rename', { category: k.key, name: t, new_name: nn.trim() },
        (j) => `Renamed: ${j.clinics_updated} clinic(s) updated${j.clinics_skipped ? `, ${j.clinics_skipped} skipped (name already used)` : ''}. Update the seed file too.`)
  }
  return (
    <div className="sub">
      <b>{`${k.label} (${k.key}) · ${k.clinics} clinic${k.clinics === 1 ? '' : 's'}`}</b>
      <div className="rows">
        {k.treatments.map((t) => (
          <div className="fu" key={t.name}>
            <div className="who"><span>{t.name}</span>{!t.active && <> <span className="sub2">(retired)</span></>}</div>
            <div className="act">
              <button type="button" className="ghost" onClick={() => void rename(t.name)}>Rename</button>
              <button type="button" className="ghost" onClick={() => t.active
                ? act('/api/admin/master-treatments/retire', { category: k.key, name: t.name }, 'Retired for new clinics.')
                : act('/api/admin/master-treatments', { category: k.key, name: t.name }, (j) => `Restored; offered to ${j.clinics_updated} clinic(s).`)}>{t.active ? 'Retire' : 'Restore'}</button>
            </div>
          </div>
        ))}
      </div>
      <div className="row">
        <label>Add a treatment<input maxLength={60} placeholder="e.g. Night guard" value={name} onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add() } }} /></label>
        <span style={{ alignSelf: 'end' }}><button type="button" onClick={add}>Add</button></span>
      </div>
    </div>
  )
}

function ClinicRow({ c, categories, act }: { c: AdminClinic; categories: Category[]; act: (path: string, body: unknown, ok: string | ((j: { from: string; to: string }) => string)) => void }) {
  const confirm = useConfirm()
  const [cat, setCat] = useState(c.category)
  useEffect(() => setCat(c.category), [c.category])
  const change = async () => {
    if (cat === c.category) return
    const label = categories.find((k) => k.key === cat)?.label ?? cat
    if (await confirm({ message: `Move ${c.name} to ${label}? The new category's treatments are added; existing entries stay.`, confirmLabel: 'Move clinic' }))
      act(`/api/admin/clinics/${encodeURIComponent(c.slug)}/category`, { category: cat }, (j) => `${c.name}: ${j.from} → ${j.to}`)
    else setCat(c.category)
  }
  return (
    <div className="fu">
      <div className="who"><span>{c.name}</span><div className="sub2">{`${c.slug} · ${c.active_treatments} active treatments`}</div></div>
      <div className="act">
        <select aria-label={'Category of ' + c.name} value={cat} onChange={(e) => setCat(e.target.value)}>{categories.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}</select>
        <button type="button" className="ghost" onClick={() => void change()}>Change</button>
      </div>
    </div>
  )
}

export default function MasterData() {
  const { tab } = useApp()
  const { can } = useSession()
  const toast = useToast()
  const [ov, setOv] = useState<Overview | null>(null)
  const [log, setLog] = useState<AuditEntry[]>([])
  const [loadErr, setLoadErr] = useState('')
  const [err, setErr] = useState('')
  const [temp, setTemp] = useState<{ name: string; pw: string } | null>(null)
  const [catKey, setCatKey] = useState(''), [catLabel, setCatLabel] = useState('')
  const [o, setO] = useState({ slug: '', name: '', category: '', email: '', owner: '', tz: 'Asia/Kolkata' })
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([api<Overview>('/api/admin/overview'), api<AuditEntry[]>('/api/admin/audit?limit=20')])
      setOv(a); setLog(b); setLoadErr('')
    } catch (e) { setLoadErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'admin' && can('platform.admin')) void load() }, [tab, can, load])

  async function act<T>(path: string, body: unknown, ok: string | ((j: T) => string)) {
    setErr('')
    try {
      const j = await api<T>(path, { method: 'POST', body })
      toast(typeof ok === 'function' ? ok(j) : ok); await load()
    } catch (e) { setErr((e as Error).message) }
  }
  const onboard = async () => {
    setErr(''); setBusy(true)
    try {
      const j = await api<OnboardResult>('/api/admin/clinics', { body: {
        slug: o.slug.trim(), name: o.name.trim(), category: o.category || ov?.categories[0]?.key, owner_email: o.email.trim(), owner_name: o.owner.trim(), timezone: o.tz.trim() || 'Asia/Kolkata' } })
      if (j.temp_password) setTemp({ name: o.owner.trim() || j.owner_email, pw: j.temp_password })
      else toast(`${j.name} created. ${j.owner_email} already has an account, so their password is unchanged.`)
      await load()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const set = (k: keyof typeof o) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setO({ ...o, [k]: e.target.value })

  return (
    <div className="scrollpanel" id="ap">
      <div className="wrap" id="adminbody">
        {loadErr && <div className="msg err">{loadErr}</div>}
        {!ov && !loadErr && <div className="msg">Loading…</div>}
        {ov && <>
          <div className="card">
            <h2>Categories and master treatments</h2>
            <Meta>Changes apply to every clinic of the category straight away. Clinics can retire what they do not need. Retiring a master treatment does not remove it from clinics that already have it.</Meta>
            {ov.categories.map((k) => <CategoryBlock key={k.key} k={k} act={(p, b, m) => void act<CountResult>(p, b, m)} />)}
            <div className="row">
              <label>New category key<input maxLength={31} placeholder="e.g. orthodontics" value={catKey} onChange={(e) => setCatKey(e.target.value)} /></label>
              <label>Label<input maxLength={40} placeholder="e.g. Orthodontics" value={catLabel} onChange={(e) => setCatLabel(e.target.value)} /></label>
            </div>
            <button type="button" className="ghost" onClick={() => { if (catKey.trim() && catLabel.trim()) { void act('/api/admin/categories', { key: catKey.trim(), label: catLabel.trim() }, 'Category added.'); setCatKey(''); setCatLabel('') } }}>Add category</button>
            <div className="warn" id="aderr">{err}</div>
          </div>

          <div className="card">
            <h2>Clinics</h2>
            <div className="rows">{ov.clinics.map((c) => <ClinicRow key={c.slug} c={c} categories={ov.categories} act={(p, b, m) => void act(p, b, m)} />)}</div>
            <div className="sub">
              <b>Onboard a clinic</b>
              <Meta>Creates the clinic with its category's treatments and its first owner, who gets a one-time temporary password. The clinic is usable straight away.</Meta>
              <div className="row">
                <label>Short name (slug)<input maxLength={40} placeholder="e.g. brightsmile" autoComplete="off" value={o.slug} onChange={set('slug')} /></label>
                <label>Clinic name<input maxLength={100} placeholder="e.g. Bright Smile Dental" autoComplete="off" value={o.name} onChange={set('name')} /></label>
              </div>
              <div className="row">
                <label>Category<select value={o.category || ov.categories[0]?.key || ''} onChange={set('category')}>{ov.categories.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}</select></label>
                <label>Time zone<input maxLength={60} placeholder="Asia/Kolkata" autoComplete="off" value={o.tz} onChange={set('tz')} /></label>
              </div>
              <div className="row">
                <label>Owner email<input type="email" maxLength={254} placeholder="owner@clinic.example" autoComplete="off" value={o.email} onChange={set('email')} /></label>
                <label>Owner full name<input maxLength={100} placeholder="e.g. Bea Owner" autoComplete="off" value={o.owner} onChange={set('owner')} /></label>
              </div>
              <button type="button" disabled={busy} onClick={() => void onboard()}>Create clinic and owner</button>
            </div>
          </div>

          <div className="card">
            <h2>Recent changes</h2>
            {!log.length && <Empty>No changes yet.</Empty>}
            <div className="rows">
              {log.map((e, i) => (
                <div className="fu" key={i}>
                  <div className="who"><span>{`${e.action} · ${e.target}`}</span><div className="sub2">{Object.entries(e.detail || {}).map(([k, v]) => `${k}: ${v}`).join(' · ')}</div></div>
                  <span className="sub2">{`${e.actor} · ${new Date(e.at * 1000).toLocaleString()}`}</span>
                </div>
              ))}
            </div>
          </div>
        </>}
      </div>
      <TempPasswordDialog name={temp?.name ?? ''} password={temp?.pw ?? null} onClose={() => setTemp(null)} />
    </div>
  )
}
