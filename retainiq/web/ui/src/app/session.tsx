// Session state: who is signed in, with which role, in which clinic. The server decides everything; the page only hides what a role cannot do.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api, configureSession, setCsrf, setDemoCode } from '../api/client'

/** Seam for tests: jsdom cannot navigate, so the integration tests replace `reload`. */
export const nav = { reload: () => location.reload() }

export const ROLE_LABEL: Record<string, string> = {
  staff: 'Staff', clinician: 'Clinician', admin: 'Admin', owner: 'Owner', platform_admin: 'Platform admin', demo: 'Demo access', none: '',
}
export interface Membership { slug: string; name: string; role: string }
export interface Me {
  role: string
  clinic?: { slug: string; name: string } | null
  user?: { name: string; email?: string } | null
  memberships?: Membership[]
  permissions?: string[]
  csrf?: string
  must_change_password?: boolean
  needs_clinic?: boolean
}
export type Phase = 'loading' | 'anon' | 'chooser' | 'forcedpw' | 'ready'

interface SessionCtx {
  phase: Phase
  role: string | null
  clinic: { slug: string; name: string } | null
  user: Me['user']
  memberships: Membership[]
  demo: boolean
  loginMessage: string
  /** Bumps on every new session or clinic switch; the app tree is keyed by it so no data survives a change of identity. */
  epoch: number
  can: (permission: string) => boolean
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  switchClinic: (slug: string) => Promise<void>
  changePassword: (current: string, next: string) => Promise<void>
  setAccessCode: (code: string) => void
}
const Ctx = createContext<SessionCtx | null>(null)
export const useSession = () => {
  const c = useContext(Ctx)
  if (!c) throw new Error('useSession outside SessionProvider')
  return c
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null)
  const [phase, setPhase] = useState<Phase>('loading')
  const [demo, setDemo] = useState(false)
  const [loginMessage, setLoginMessage] = useState('')
  const [epoch, setEpoch] = useState(0)
  const roleRef = useRef<string | null>(null)

  const toAnon = useCallback((msg = '') => {
    setCsrf(null); setMe(null); roleRef.current = null; setLoginMessage(msg); setPhase('anon'); setEpoch((e) => e + 1)
  }, [])

  const start = useCallback((j: Me) => {
    if (j.csrf) setCsrf(j.csrf)
    setMe(j); roleRef.current = j.role
    setPhase(j.must_change_password ? 'forcedpw' : j.needs_clinic ? 'chooser' : 'ready')   // nothing of the app shows before a forced password change
    setEpoch((e) => e + 1)
  }, [])

  const init = useCallback(async () => {
    setCsrf(null); setMe(null); roleRef.current = null
    try { const cfg = await api<{ demo_codes: boolean }>('/api/config'); setDemo(!!cfg.demo_codes) } catch { /* demo box stays hidden */ }
    try { start(await api<Me>('/api/me')) } catch (e) { toAnon((e as { status?: number }).status === 0 ? 'Network error.' : '') }
  }, [start, toAnon])

  useEffect(() => { void init() }, [init])

  // A session that ends (idle timeout, signed out elsewhere, disabled) returns to the sign-in screen.
  useEffect(() => {
    configureSession(phase !== 'loading' && phase !== 'anon' && me?.role !== 'demo', () => toAnon('Your session ended. Please sign in again.'))
  }, [phase, me, toAnon])

  const perms = useMemo(() => new Set(phase === 'ready' || phase === 'chooser' ? me?.permissions ?? [] : []), [me, phase])

  const value: SessionCtx = {
    phase, role: me?.role ?? null, clinic: me?.clinic ?? null, user: me?.user ?? null, memberships: me?.memberships ?? [], demo, loginMessage, epoch,
    can: (p) => perms.has(p),
    login: async (email, password) => { start(await api<Me>('/api/auth/login', { body: { email, password } })) },
    logout: async () => { try { await api('/api/auth/logout', { method: 'POST' }) } catch { /* reload anyway */ } nav.reload() },   // reload: no data survives in memory
    switchClinic: async (slug) => { start(await api<Me>('/api/auth/switch-clinic', { body: { slug } })) },
    changePassword: async (current, next) => {
      await api('/api/auth/change-password', { body: { current, new: next } })
      if (phase === 'forcedpw') await init()
    },
    setAccessCode: (code) => { setDemoCode(code); void init() },
  }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
