import { useState, type FormEvent } from 'react'
import { useSession, ROLE_LABEL } from '../../app/session'
import { Dialog } from '../../components/Dialog'
import { useToast } from '../../components/Toast'
import { Warn, Meta } from '../../components/ui'

export function LoginScreen() {
  const { login, loginMessage } = useSession()
  const [email, setEmail] = useState(''), [pw, setPw] = useState(''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try { await login(email, pw) } catch (x) { setErr((x as Error).message) } finally { setPw(''); setBusy(false) }
  }
  return (
    <div className="authscreen" id="login">
      <div className="card authcard">
        <h1>Sign in</h1>
        <form onSubmit={submit}>
          <label>Email<input id="lemail" type="email" autoComplete="username" required maxLength={254} autoFocus value={email} onChange={(e) => setEmail(e.target.value)} /></label>
          <label>Password<input id="lpass" type="password" autoComplete="current-password" required maxLength={200} value={pw} onChange={(e) => setPw(e.target.value)} /></label>
          <Warn>{err || loginMessage}</Warn>
          <button id="lbtn" type="submit" disabled={busy}>Sign in</button>
        </form>
        <Meta>Forgot your password? Ask your clinic owner or admin to reset it.</Meta>
      </div>
    </div>
  )
}

export function ClinicChooser() {
  const { memberships, switchClinic } = useSession()
  const toast = useToast()
  return (
    <div className="authscreen">
      <div className="card authcard">
        <h1>Choose a clinic</h1>
        <Meta>Your account belongs to more than one clinic.</Meta>
        <div className="opts">
          {memberships.map((m) => (
            <button key={m.slug} type="button" onClick={() => switchClinic(m.slug).catch((e) => toast(e.message))}>{m.name} — {ROLE_LABEL[m.role] || m.role}</button>
          ))}
        </div>
      </div>
    </div>
  )
}

/** Change password; with `forced` it is the first-sign-in screen and cannot be dismissed. */
export function PasswordDialog({ open, forced, onClose }: { open: boolean; forced: boolean; onClose: () => void }) {
  const { changePassword } = useSession()
  const toast = useToast()
  const [cur, setCur] = useState(''), [n1, setN1] = useState(''), [n2, setN2] = useState(''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setErr('')
    if (n1 !== n2) { setErr('The two new passwords do not match.'); return }
    setBusy(true)
    try { await changePassword(cur, n1); onClose(); if (!forced) toast('Password changed. Your other devices were signed out.') }
    catch (x) { setErr((x as Error).message) } finally { setBusy(false) }
  }
  return (
    <Dialog open={open} forced={forced} onClose={onClose} label="Change password">
      <form onSubmit={submit} id="pwform">
        <h2>{forced ? 'Choose your own password' : 'Change password'}</h2>
        {forced && <Meta>You signed in with a temporary password. Choose a new one to continue.</Meta>}
        <label>Current password<input id="pwcur" type="password" autoComplete="current-password" maxLength={200} autoFocus value={cur} onChange={(e) => setCur(e.target.value)} /></label>
        <label>New password (at least 12 characters)<input id="pwnew" type="password" autoComplete="new-password" maxLength={200} value={n1} onChange={(e) => setN1(e.target.value)} /></label>
        <label>Repeat new password<input id="pwnew2" type="password" autoComplete="new-password" maxLength={200} value={n2} onChange={(e) => setN2(e.target.value)} /></label>
        <Warn>{err}</Warn>
        <div className="actions">
          {!forced && <button type="button" className="ghost" onClick={onClose}>Cancel</button>}
          <button type="submit" disabled={busy}>Save password</button>
        </div>
      </form>
    </Dialog>
  )
}
