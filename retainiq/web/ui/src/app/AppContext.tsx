// Cross-feature state: the active tab, the open patient profile, "start an entry for this patient", dashboard freshness and the clinic's treatments.
// Features talk to each other only through this context, never by importing each other's internals.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api } from '../api/client'
import { useSession } from './session'

export type Tab = 'dash' | 'inbox' | 'outreach' | 'ask' | 'entry' | 'patients' | 'settings' | 'admin'
export const TABS: Tab[] = ['dash', 'inbox', 'outreach', 'ask', 'entry', 'patients', 'settings', 'admin']
export const TAB_LABEL: Record<Tab, string> = { dash: 'Dashboard', inbox: 'Inbox', outreach: 'Outreach', ask: 'Ask', entry: 'New entry', patients: 'Patients', settings: 'Settings', admin: 'Admin' }
const TAB_PERM: Record<string, string> = { dash: 'dashboard.view', inbox: 'inbox.view', outreach: 'outreach.view', ask: 'agent.ask', entry: 'entry.create', patients: 'patients.view' }

export type EntryKind = 'appointment' | 'followup' | 'lead' | 'patient' | 'visit' | 'episode'
export interface PatientRef { patient_id: string; name: string }
export interface EntryRequest { kind: EntryKind; patient: PatientRef | null; nonce: number }
export interface Notices { waiting: number; overdue: number; awaiting: number; sequences: number }
export interface ProviderHours { weekday: number; start: string; end: string }
export interface Provider { provider_id: string; display_name: string; role: string; active: boolean; hours: ProviderHours[] }
export interface Treatment { id: number; name: string; active?: boolean; source?: string }

interface AppCtx {
  tab: Tab
  setTab: (t: Tab) => void
  allowedTabs: Tab[]
  /** Patient profile: set by openProfile (from a list, the agent's answer, a dialog, or #patient/<id> in the URL). */
  profileId: string | null
  profileNonce: number
  openProfile: (id: string, fromHash?: boolean) => void
  /** Reload the open profile (after a change made in a dialog). */
  reloadProfile: () => void
  /** "Book appointment" etc. from a profile: switches to New entry with the patient chosen. The Entry feature consumes the request. */
  startEntry: (kind: EntryKind, patient: PatientRef | null) => void
  /** What needs attention, for the bell. The dashboard fills it in each time it loads. */
  notices: Notices
  setNotices: (n: Notices) => void
  entryRequest: EntryRequest | null
  /** The clinic's own date (server-side). Visits dated after it have not happened yet. */
  clinicToday: string | null
  setClinicToday: (d: string) => void
  /** Dashboard freshness: `invalidateDash()` marks it stale (refetched when next shown); `refreshDash()` refetches now. */
  dashStale: boolean
  dashRefresh: number
  invalidateDash: () => void
  refreshDash: () => void
  markDashFresh: () => void
  /** The clinic's active treatments (drive every treatment dropdown). */
  treatments: Treatment[]
  treatmentLabel: string
  reloadTreatments: () => Promise<void>
  /** The clinic's active providers (the booking form's dropdown). Empty for a clinic that has not set any up. */
  providers: Provider[]
  reloadProviders: () => Promise<void>
}
const Ctx = createContext<AppCtx | null>(null)
export const useApp = () => {
  const c = useContext(Ctx)
  if (!c) throw new Error('useApp outside AppProvider')
  return c
}

export function AppProvider({ children }: { children: ReactNode }) {
  const { can } = useSession()
  const allowedTabs = useMemo(
    () => TABS.filter((t) => (t === 'settings' ? can('clinic.catalog') || can('users.manage') : t === 'admin' ? can('platform.admin') : can(TAB_PERM[t]))),
    [can],
  )
  const [tab, setTabState] = useState<Tab>(allowedTabs[0] ?? 'dash')
  const [profileId, setProfileId] = useState<string | null>(null)
  const [profileNonce, setProfileNonce] = useState(0)
  const [entryRequest, setEntryRequest] = useState<EntryRequest | null>(null)
  const [notices, setNotices] = useState<Notices>({ waiting: 0, overdue: 0, awaiting: 0, sequences: 0 })
  const [clinicToday, setClinicToday] = useState<string | null>(null)
  const [dashStale, setDashStale] = useState(true)
  const [dashRefresh, setDashRefresh] = useState(0)
  const [treatments, setTreatments] = useState<Treatment[]>([])
  const [treatmentLabel, setTreatmentLabel] = useState('')
  const [providers, setProviders] = useState<Provider[]>([])
  const nonce = useRef(0)

  const setTab = useCallback((t: Tab) => { setTabState(t) }, [])
  const openProfile = useCallback((id: string, fromHash?: boolean) => {
    setProfileId(id); setProfileNonce((n) => n + 1); setTabState('patients')
    if (!fromHash) history.replaceState(null, '', '#patient/' + id)
  }, [])
  const reloadProfile = useCallback(() => setProfileNonce((n) => n + 1), [])
  const startEntry = useCallback((kind: EntryKind, patient: PatientRef | null) => {
    setEntryRequest({ kind, patient, nonce: ++nonce.current }); setTabState('entry')
  }, [])
  const invalidateDash = useCallback(() => setDashStale(true), [])
  const refreshDash = useCallback(() => setDashRefresh((n) => n + 1), [])
  const markDashFresh = useCallback(() => setDashStale(false), [])

  const reloadTreatments = useCallback(async () => {
    if (!can('treatments.list')) return
    try {
      const j = await api<{ treatments: Treatment[]; label?: string }>('/api/treatments')
      setTreatments(j.treatments); setTreatmentLabel(j.label ?? '')
    } catch { /* the dropdown keeps its previous list */ }
  }, [can])

  const reloadProviders = useCallback(async () => {
    if (!can('providers.list')) return
    try { setProviders(await api<Provider[]>('/api/providers')) } catch { /* the dropdown keeps its previous list */ }
  }, [can])

  useEffect(() => {
    void reloadTreatments(); void reloadProviders()
    if (can('patients.view')) {
      const m = location.hash.match(/^#patient\/([0-9a-f-]{36})$/)
      if (m) openProfile(m[1], true)
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(() => {
    const h = () => { const m = location.hash.match(/^#patient\/([0-9a-f-]{36})$/); if (m && can('patients.view')) openProfile(m[1], true) }
    addEventListener('hashchange', h)
    return () => removeEventListener('hashchange', h)
  }, [can, openProfile])

  const value: AppCtx = {
    tab, setTab, allowedTabs, profileId, profileNonce, openProfile, reloadProfile, startEntry, notices, setNotices, entryRequest, clinicToday, setClinicToday,
    dashStale, dashRefresh, invalidateDash, refreshDash, markDashFresh, treatments, treatmentLabel, reloadTreatments, providers, reloadProviders,
  }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
