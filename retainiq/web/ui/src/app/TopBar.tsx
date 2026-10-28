// The application bar from the design mockup: clinic switcher, global patient search, New Patient and Quick Campaign, notifications, profile.
// Below it, the section tabs. A platform administrator gets the same bar without the clinic-only controls.
import { Bell, Building2, Check, ChevronDown, Megaphone, UserPlus, Activity, Sun, Moon } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { Avatar, KBtn, SearchBox, cx } from '../components/kit'
import { PasswordDialog } from '../features/auth/Auth'
import type { PatientPick } from '../lib/format'
import { TAB_LABEL, useApp } from './AppContext'
import { ROLE_LABEL, useSession } from './session'

/** Closes a menu on a click elsewhere or Escape. */
function useDismiss(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const click = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) close() }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    document.addEventListener('mousedown', click); document.addEventListener('keydown', key)
    return () => { document.removeEventListener('mousedown', click); document.removeEventListener('keydown', key) }
  }, [open, close])
  return ref
}

function ClinicSwitcher() {
  const { clinic, memberships, switchClinic } = useSession()
  const [open, setOpen] = useState(false)
  const ref = useDismiss(open, () => setOpen(false))
  const many = memberships.length > 1
  return (
    <div className="relative" ref={ref}>
      <button id="clinicbtn" type="button" aria-expanded={open} aria-haspopup={many ? 'listbox' : undefined} onClick={() => many && setOpen(!open)}
        className="!min-h-0 flex items-center gap-2 !rounded-md !border !border-border !bg-card !px-2.5 !py-1.5 !text-[13px] !font-semibold !text-fg hover:!bg-soft">
        <Building2 size={15} className="text-accent" aria-hidden="true" /><span id="apptitle" className="max-w-[190px] truncate">{clinic?.name ?? 'RetainIQ'}</span>
        {many && <ChevronDown size={14} className="text-muted" aria-hidden="true" />}
      </button>
      {open && (
        <ul role="listbox" className="absolute left-0 top-full z-40 mt-1 w-64 rounded-md border border-border bg-card p-1 shadow-card">
          {memberships.map((m) => (
            <li key={m.slug}><button type="button" role="option" aria-selected={m.slug === clinic?.slug} onClick={() => { setOpen(false); void switchClinic(m.slug) }}
              className="!min-h-0 flex w-full items-center justify-between !rounded !border-0 !bg-transparent !px-2.5 !py-2 text-left !text-[13px] !text-fg hover:!bg-soft">{m.name}{m.slug === clinic?.slug && <Check size={14} className="text-accent" />}</button></li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** Find a patient by name or phone from anywhere. Results come from the clinic's own patients; "/" focuses the box. */
function GlobalSearch() {
  const { openProfile } = useApp()
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<PatientPick[]>([])
  const [open, setOpen] = useState(false)
  const ref = useDismiss(open, () => setOpen(false))
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement
      if (e.key === '/' && !/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) { e.preventDefault(); document.getElementById('gsearch')?.focus() }
    }
    addEventListener('keydown', key)
    return () => removeEventListener('keydown', key)
  }, [])
  useEffect(() => {
    const v = q.trim()
    if (v.length < 2) { setHits([]); return }
    let live = true
    const t = setTimeout(async () => {
      try { const r = await api<PatientPick[]>('/api/patients?q=' + encodeURIComponent(v)); if (live) { setHits(r); setOpen(true) } } catch { if (live) setHits([]) }
    }, 250)
    return () => { live = false; clearTimeout(t) }
  }, [q])
  return (
    <div className="relative order-last w-full min-w-0 md:order-none md:w-auto md:max-w-md md:flex-1" ref={ref}>
      <SearchBox id="gsearch" value={q} onChange={(v) => { setQ(v); setOpen(true) }} placeholder="Search patients by name or phone" kbd="/" />
      {open && q.trim().length >= 2 && (
        <ul id="gsearchres" className="absolute inset-x-0 top-full z-40 mt-1 max-h-80 overflow-auto rounded-md border border-border bg-card p-1 shadow-card">
          {hits.map((p) => (
            <li key={p.patient_id}>
              <button type="button" onClick={() => { setOpen(false); setQ(''); openProfile(p.patient_id) }}
                className="!min-h-0 flex w-full items-center gap-2.5 !rounded !border-0 !bg-transparent !px-2 !py-1.5 text-left !text-fg hover:!bg-soft">
                <Avatar name={p.name} size={26} /><span className="min-w-0 flex-1"><span className="block truncate text-[13px] font-semibold">{p.name}</span><span className="block truncate text-[11px] text-muted">{p.detail}</span></span>
                {p.consent_status !== 'granted' && <span className="shrink-0 text-[10px] text-warn">consent: {p.consent_status}</span>}
              </button>
            </li>
          ))}
          {!hits.length && <li className="px-2.5 py-2 text-[13px] text-muted">No patients found.</li>}
        </ul>
      )}
    </div>
  )
}

function Bell_() {
  const { notices, setTab } = useApp()
  const { can } = useSession()
  const [open, setOpen] = useState(false)
  const ref = useDismiss(open, () => setOpen(false))
  const items = [
    can('inbox.view') && notices.waiting > 0 && { n: notices.waiting, text: `conversation${notices.waiting === 1 ? '' : 's'} waiting for a reply`, tab: 'inbox' as const },
    can('outreach.send') && notices.sequences > 0 && { n: notices.sequences, text: `message${notices.sequences === 1 ? '' : 's'} ready to send`, tab: 'outreach' as const },
    can('dashboard.view') && notices.overdue > 0 && { n: notices.overdue, text: `overdue follow-up${notices.overdue === 1 ? '' : 's'}`, tab: 'dash' as const },
    can('dashboard.view') && notices.awaiting > 0 && { n: notices.awaiting, text: `appointment${notices.awaiting === 1 ? '' : 's'} to close out`, tab: 'dash' as const },
  ].filter(Boolean) as { n: number; text: string; tab: 'inbox' | 'outreach' | 'dash' }[]
  const total = items.reduce((a, i) => a + i.n, 0)
  return (
    <div className="relative" ref={ref}>
      <button id="bellbtn" type="button" aria-label={`Notifications, ${total} need attention`} aria-expanded={open} onClick={() => setOpen(!open)}
        className="!min-h-0 relative grid h-8 w-8 place-items-center !rounded-md !border-0 !bg-transparent !p-0 !text-muted hover:!bg-soft"><Bell size={17} aria-hidden="true" />
        {total > 0 && <span className="absolute right-1 top-1 h-2 w-2 rounded-full bg-bad ring-2 ring-card" />}</button>
      {open && (
        <div className="absolute right-0 top-full z-40 mt-1 w-72 rounded-md border border-border bg-card p-1 shadow-card">
          <div className="px-2.5 py-2 text-[11px] font-semibold uppercase tracking-wide text-muted">Needs your attention</div>
          {items.map((i) => (
            <button key={i.text} type="button" onClick={() => { setOpen(false); setTab(i.tab) }}
              className="!min-h-0 flex w-full items-center gap-2 !rounded !border-0 !bg-transparent !px-2.5 !py-2 text-left !text-[13px] !text-fg hover:!bg-soft"><b className="tabular-nums">{i.n}</b>{i.text}</button>
          ))}
          {!items.length && <div className="px-2.5 py-3 text-[13px] text-muted">You're all caught up.</div>}
        </div>
      )}
    </div>
  )
}

function ProfileMenu() {
  const { role, user, logout } = useSession()
  const [open, setOpen] = useState(false), [pw, setPw] = useState(false)
  const [dark, setDark] = useState(() => document.documentElement.dataset.theme === 'dark' || (!document.documentElement.dataset.theme && typeof matchMedia === 'function' && matchMedia('(prefers-color-scheme: dark)').matches))
  const ref = useDismiss(open, () => setOpen(false))
  const name = user?.name ?? 'Demo access'
  const item = 'block w-full !min-h-0 !rounded !border-0 !bg-transparent !px-2.5 !py-1.5 text-left !text-[13px] !text-fg hover:!bg-soft'
  return (
    <div className="relative" ref={ref} id="usermenu">
      <button id="profilebtn" type="button" aria-label="Profile menu" aria-expanded={open} onClick={() => setOpen(!open)}
        className="!min-h-0 flex items-center gap-1.5 !rounded-md !border-0 !bg-transparent !p-0.5 hover:!bg-soft"><Avatar name={name} size={30} /><ChevronDown size={13} className="text-muted" aria-hidden="true" /></button>
      {open && (
        <div className="absolute right-0 top-full z-40 mt-1 w-56 rounded-md border border-border bg-card p-1 shadow-card">
          <div className="px-2.5 py-2"><div id="whoami" className="text-[13px] font-semibold">{name}</div><div className="text-xs text-muted">{ROLE_LABEL[role ?? ''] || role}</div></div>
          {role !== 'demo' && <button id="pwbtn" type="button" className={item} onClick={() => { setOpen(false); setPw(true) }}>Change password</button>}
          <button type="button" className={cx(item, 'flex items-center gap-2')} onClick={() => {
            const next = !dark; setDark(next); document.documentElement.dataset.theme = next ? 'dark' : 'light'
          }}>{dark ? <Sun size={14} aria-hidden="true" /> : <Moon size={14} aria-hidden="true" />}{dark ? 'Light theme' : 'Dark theme'}</button>
          {role !== 'demo' && <button id="outbtn" type="button" className={item} onClick={() => void logout()}>Sign out</button>}
        </div>
      )}
      <PasswordDialog open={pw} forced={false} onClose={() => setPw(false)} />
    </div>
  )
}

export function TopBar() {
  const { role, demo, can, setAccessCode } = useSession()
  const { tab, setTab, allowedTabs, startEntry } = useApp()
  const platform = can('platform.admin')
  return (
    <header className="sticky top-0 z-30 border-b border-border bg-card/95 backdrop-blur" style={{ paddingLeft: 'max(16px, env(safe-area-inset-left))', paddingRight: 'max(16px, env(safe-area-inset-right))' }}>
      <div className="mx-auto flex max-w-[1400px] flex-wrap items-center gap-3 py-2.5">
        {platform ? (
          <div className="flex items-center gap-2 font-bold"><span className="grid h-6 w-6 place-items-center rounded-md bg-accent text-accent-fg"><Activity size={14} aria-hidden="true" /></span><span id="apptitle">Platform administration</span></div>
        ) : (
          <><ClinicSwitcher />{can('patients.view') && <GlobalSearch />}</>
        )}
        <div className="ml-auto flex items-center gap-2">
          {demo && <input id="code" type="password" placeholder="Demo access code" autoComplete="off" onChange={(e) => setAccessCode(e.target.value)} className="!min-h-0 !w-40 !py-1.5 !text-[13px]" />}
          {!platform && can('entry.create') && <KBtn variant="outline" icon={UserPlus} className="!py-2" id="newpatient" onClick={() => startEntry('patient', null)}>New Patient</KBtn>}
          {!platform && can('outreach.view') && <KBtn variant="primary" icon={Megaphone} className="!py-2" id="quickcampaign" onClick={() => setTab('outreach')}>Quick Campaign</KBtn>}
          {!platform && <Bell_ />}
          {role && <ProfileMenu />}
        </div>
      </div>
      {allowedTabs.length > 1 && (
        <nav className="mx-auto -mb-px flex max-w-[1400px] gap-1 overflow-x-auto" aria-label="Sections">
          {allowedTabs.map((t) => (
            <button key={t} id={'t-' + t} type="button" aria-current={t === tab ? 'page' : undefined} onClick={() => setTab(t)}
              className={cx('!min-h-0 whitespace-nowrap !rounded-none !border-0 !border-b-2 !bg-transparent !px-3 !py-2 !text-[13px] !font-semibold',
                t === tab ? '!border-accent !text-fg' : '!border-transparent !text-muted hover:!text-fg')}>{TAB_LABEL[t]}</button>
          ))}
        </nav>
      )}
    </header>
  )
}
