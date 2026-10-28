import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useConfirm } from '../../components/ConfirmDialog'
import { useToast } from '../../components/Toast'
import { Meta, Warn } from '../../components/ui'

interface Account { channel: string; display_phone: string | null; phone_number_id: string | null; status: 'pending' | 'active' | 'error' | 'disabled'; updated_at: string }
interface ChannelInfo { accounts: Account[]; can_store_credentials: boolean }
interface Check { ok: boolean; error: string | null; latency_ms: number }

const STATUS_TEXT: Record<string, string> = { active: 'Connected', pending: 'Waiting for a check', error: 'Check failed', disabled: 'Not connected' }

/** The clinic's own WhatsApp Business number. The access token is sent once, stored encrypted on the server and never shown again. */
export function WhatsAppCard() {
  const { tab } = useApp()
  const toast = useToast()
  const confirm = useConfirm()
  const [info, setInfo] = useState<ChannelInfo | null>(null)
  const [phone, setPhone] = useState(''), [pnid, setPnid] = useState(''), [waba, setWaba] = useState(''), [token, setToken] = useState('')
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)

  const load = useCallback(async () => { try { setInfo(await api<ChannelInfo>('/api/channels')); setErr('') } catch (e) { setErr((e as Error).message) } }, [])
  useEffect(() => { if (tab === 'settings') void load() }, [tab, load])
  const account = info?.accounts.find((a) => a.channel === 'whatsapp' && a.status !== 'disabled')

  const fail = (e: unknown) => setErr(e instanceof ApiError ? e.fullMessage : 'Something went wrong.')
  const report = (c: Check) => (c.ok ? toast('WhatsApp is connected.') : setErr(`The check failed: ${c.error ?? 'unknown error'}. Check the token and ids in your Meta dashboard.`))
  const connect = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try { report(await api<Check>('/api/channels/whatsapp', { body: { phone_number_id: pnid.trim(), business_account_id: waba.trim(), display_phone: phone.trim(), access_token: token } })); setToken(''); await load() }
    catch (x) { fail(x) } finally { setBusy(false) }
  }
  const recheck = async () => { setBusy(true); setErr(''); try { report(await api<Check>('/api/channels/whatsapp/verify', { method: 'POST' })); await load() } catch (x) { fail(x) } finally { setBusy(false) } }
  const disconnect = async () => {
    if (!(await confirm({ message: 'Disconnect WhatsApp? The stored token is deleted and replies stop. Past messages stay.', confirmLabel: 'Disconnect' }))) return
    try { await api('/api/channels/whatsapp/disable', { method: 'POST' }); toast('WhatsApp disconnected.'); await load() } catch (x) { fail(x) }
  }

  return (
    <div className="card" id="wacard">
      <h2>WhatsApp</h2>
      {account ? (
        <div className="fu">
          <div className="who"><b>{account.display_phone || account.phone_number_id}</b><div className="sub2">{STATUS_TEXT[account.status]}</div></div>
          <div className="act"><button type="button" className="ghost" disabled={busy} onClick={() => void recheck()}>Check again</button><button type="button" className="ghost" onClick={() => void disconnect()}>Disconnect</button></div>
        </div>
      ) : <Meta>Not connected. Patients who message your number will appear in the Inbox, and staff can reply from there.</Meta>}
      {info && !info.can_store_credentials && <Warn>This server has no CHANNEL_SECRET_KEY, so a token cannot be stored. Ask whoever runs the server to set it.</Warn>}
      <form onSubmit={connect} className="sub" id="waform">
        <b>{account ? 'Replace the connection' : 'Connect your number'}</b>
        <div className="row">
          <label>Phone number id<input id="wa-pnid" inputMode="numeric" autoComplete="off" value={pnid} onChange={(e) => setPnid(e.target.value)} placeholder="from Meta: WhatsApp → API setup" /></label>
          <label>Business account id<input id="wa-waba" inputMode="numeric" autoComplete="off" value={waba} onChange={(e) => setWaba(e.target.value)} /></label>
        </div>
        <div className="row">
          <label>Number shown to patients (optional)<input id="wa-phone" autoComplete="off" maxLength={30} value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+91 98765 43210" /></label>
          <label>Access token<input id="wa-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} /></label>
        </div>
        <div className="actions"><button id="wa-connect" type="submit" disabled={busy || !pnid || !waba || token.length < 20 || info?.can_store_credentials === false}>Connect and check</button></div>
      </form>
      <Warn>{err}</Warn>
      <Meta>In your Meta app, set the webhook callback to <b>{location.origin}/api/webhooks/whatsapp</b> and subscribe to “messages”. The token is stored encrypted and is never shown again; replies are only sent within WhatsApp's 24-hour window and never to a patient who opted out.</Meta>
    </div>
  )
}
