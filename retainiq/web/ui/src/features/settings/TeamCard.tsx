import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { ROLE_LABEL, useSession } from '../../app/session'
import { useConfirm } from '../../components/ConfirmDialog'
import { TempPasswordDialog } from '../../components/TempPasswordDialog'
import { useToast } from '../../components/Toast'
import { Users } from 'lucide-react'
import { KBtn } from '../../components/kit'
import { Badge, Warn } from '../../components/ui'
import { SettingsCard, SUB } from './SettingsCard'
import type { TeamAddResult, TeamUser } from './types'

export function TeamCard() {
  const { tab } = useApp()
  const { role, clinic } = useSession()
  const toast = useToast()
  const confirm = useConfirm()
  const manageRoles = role === 'owner' ? ['owner', 'admin', 'clinician', 'staff'] : ['admin', 'clinician', 'staff']
  const [users, setUsers] = useState<TeamUser[]>([])
  const [err, setErr] = useState('')
  const [temp, setTemp] = useState<{ name: string; pw: string } | null>(null)
  const [email, setEmail] = useState(''), [name, setName] = useState(''), [newRole, setNewRole] = useState('staff')

  const load = useCallback(async () => {
    try { setUsers(await api<TeamUser[]>('/api/users')) } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'settings') void load() }, [tab, load])

  async function act<T>(path: string, body: unknown, okMsg: string | null, onFail?: () => void): Promise<T | null> {
    setErr('')
    try {
      const j = await api<T>(path, { method: 'POST', body })
      if (okMsg) toast(okMsg)
      await load()
      return j
    } catch (e) { setErr((e as Error).message); onFail?.(); return null }
  }

  const add = async () => {
    const n = name.trim()
    const j = await act<TeamAddResult>('/api/users', { email: email.trim(), name: n, role: newRole }, null)
    if (j) {
      setEmail(''); setName('')
      if (j.temp_password) setTemp({ name: n, pw: j.temp_password })
      else toast('Added to the team. They already have an account and keep their password.')
    }
  }
  const reset = async (u: TeamUser) => {
    if (!(await confirm({ message: `Reset the password for ${u.name}? They are signed out everywhere and must choose a new one.`, confirmLabel: 'Reset password' }))) return
    const x = await act<TeamAddResult>(`/api/users/${u.user_id}/reset-password`, undefined, 'Password reset.')
    if (x?.temp_password) setTemp({ name: u.name, pw: x.temp_password })
  }

  return (
    <SettingsCard id="teamcard" icon={Users} title="Team" sub={`${users.filter((u) => u.status === 'active').length} active in ${clinic ? clinic.name : 'this clinic'}`}
      help={<p>New people get a temporary password to pass on securely; they must change it at first sign-in.</p>}>
      <div className="rows" id="teamlist">
        {users.map((u) => {
          const manageable = manageRoles.includes(u.role) && !u.you
          return (
            <div className="fu" key={u.user_id}>
              <div className="who">
                <span>{u.name + (u.you ? ' (you)' : '')}</span>
                <div className="sub2">{u.email + (u.must_change_password ? ' · temporary password' : '') + (u.last_login_at ? ' · last sign-in ' + u.last_login_at.slice(0, 10) : ' · never signed in')}</div>
              </div>
              <div className="act">
                {/* controlled by the server value: a refused change leaves the old role showing */}
                <select aria-label={'Role of ' + u.name} value={u.role} disabled={!manageable}
                  onChange={(e) => void act(`/api/users/${u.user_id}/role`, { role: e.target.value }, 'Role updated.')}>
                  {[...new Set([...manageRoles, u.role])].map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
                </select>
                {u.status === 'disabled' && <Badge cls="overdue">no access</Badge>}
                {manageable && <>
                  <KBtn onClick={() => void act(`/api/users/${u.user_id}/active`, { active: u.status !== 'active' }, u.status === 'active' ? 'Access removed.' : 'Access restored.')}>
                    {u.status === 'active' ? 'Remove access' : 'Restore access'}</KBtn>
                  <KBtn onClick={() => void reset(u)}>Reset password</KBtn>
                </>}
              </div>
            </div>
          )
        })}
      </div>
      <div className={SUB}>
      <b className="text-[13px]">Add a person</b>
      <div className="row">
        <label>Email<input id="nuemail" type="email" maxLength={254} autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} /></label>
        <label>Full name<input id="nuname" maxLength={100} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} /></label>
      </div>
      <div className="row">
        <label>Role<select id="nurole" value={newRole} onChange={(e) => setNewRole(e.target.value)}>{manageRoles.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}</select></label>
        <span style={{ alignSelf: 'end' }}><button id="nuadd" type="button" onClick={() => void add()}>Add person</button></span>
      </div>
      </div>
      <Warn>{err}</Warn>
      <TempPasswordDialog name={temp?.name ?? ''} password={temp?.pw ?? null} onClose={() => setTemp(null)} />
    </SettingsCard>
  )
}
