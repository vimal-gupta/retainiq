import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import { useConfirm } from '../../components/ConfirmDialog'
import { TempPasswordDialog } from '../../components/TempPasswordDialog'
import { useToast } from '../../components/Toast'
import { Card, Empty, Meta, Warn } from '../../components/ui'
import type { Category, OnboardResult, Overview, SignupRequest } from './types'

const slugFrom = (name: string) => name.toLowerCase().replace(/[^a-z0-9]+/g, '').slice(0, 30)

function Request({ r, categories, onApprove, onReject }: { r: SignupRequest; categories: Category[]; onApprove: (slug: string, category: string) => void; onReject: () => void }) {
  const [slug, setSlug] = useState(slugFrom(r.clinic_name))
  const [cat, setCat] = useState('')
  return (
    <div className="fu">
      <div className="who">
        <b>{r.clinic_name}</b> <span className="sub2">{r.city}</span>
        <div className="sub2">{[r.contact_name, r.email, r.phone, r.created_at.slice(0, 10)].filter(Boolean).join(' · ')}</div>
        {r.place_id && <div className="sub2"><a href={'https://www.google.com/maps/place/?q=place_id:' + encodeURIComponent(r.place_id)} target="_blank" rel="noopener noreferrer">The business they picked</a></div>}
        {r.account_exists && <Warn>An account with this email already exists. Approving adds the new clinic to it: check the request is really theirs.</Warn>}
      </div>
      <div className="act">
        <input aria-label={'Short name for ' + r.clinic_name} maxLength={40} value={slug} onChange={(e) => setSlug(e.target.value)} />
        <select aria-label={'Category for ' + r.clinic_name} value={cat || categories[0]?.key || ''} onChange={(e) => setCat(e.target.value)}>{categories.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}</select>
        <button type="button" disabled={!slug.trim() || !categories.length} onClick={() => onApprove(slug.trim(), cat || categories[0]!.key)}>Approve</button>
        <button type="button" className="ghost" onClick={onReject}>Reject</button>
      </div>
    </div>
  )
}

/** Requests from the public page. Approving creates the clinic and its first owner; rejecting deletes the request. */
export function Signups() {
  const toast = useToast()
  const confirm = useConfirm()
  const [rows, setRows] = useState<SignupRequest[] | null>(null)
  const [categories, setCategories] = useState<Category[]>([])
  const [err, setErr] = useState('')
  const [temp, setTemp] = useState<{ name: string; pw: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([api<SignupRequest[]>('/api/admin/signups'), api<Overview>('/api/admin/overview')])
      setRows(a); setCategories(b.categories)
    } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { void load() }, [load])

  const approve = async (r: SignupRequest, slug: string, category: string) => {
    setErr('')
    try {
      const j = await api<OnboardResult>(`/api/admin/signups/${r.id}/approve`, { body: { slug, category } })
      if (j.temp_password) setTemp({ name: r.contact_name, pw: j.temp_password })
      else toast(`${j.name} created. ${j.owner_email} already has an account, so their password is unchanged.`)
    } catch (e) { setErr((e as Error).message) }
    await load()
  }
  const reject = async (r: SignupRequest) => {
    if (!(await confirm({ message: `Reject the request from ${r.clinic_name}? Their contact details are deleted.`, confirmLabel: 'Reject' }))) return
    setErr('')
    try { await api(`/api/admin/signups/${r.id}/reject`, { method: 'POST', body: {} }) } catch (e) { setErr((e as Error).message) }
    await load()
  }

  return (
    <div id="signups">
      <Card title="Requests to join">
        <Meta>Check the clinic is real before approving. Send the temporary password to the contact yourself: nothing is emailed.</Meta>
        <div className="rows">{rows?.map((r) => <Request key={r.id} r={r} categories={categories} onApprove={(s, c) => void approve(r, s, c)} onReject={() => void reject(r)} />)}</div>
        {rows && !rows.length && <Empty>No requests waiting.</Empty>}
        <Warn>{err}</Warn>
      </Card>
      <TempPasswordDialog name={temp?.name ?? ''} password={temp?.pw ?? null} onClose={() => setTemp(null)} />
    </div>
  )
}
