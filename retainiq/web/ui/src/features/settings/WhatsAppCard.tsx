import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useConfirm } from '../../components/ConfirmDialog'
import { useToast } from '../../components/Toast'
import { MessageCircle } from 'lucide-react'
import { KBadge, KBtn } from '../../components/kit'
import { Warn } from '../../components/ui'
import { SettingsCard, SUB } from './SettingsCard'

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

  const tone = account?.status === 'active' ? 'good' : account?.status === 'error' ? 'bad' : 'warn'
  const form = (
    <form onSubmit={connect} className="flex flex-col gap-3" id="waform">
      <div className="row">
        <label>Phone number id<input id="wa-pnid" inputMode="numeric" autoComplete="off" value={pnid} onChange={(e) => setPnid(e.target.value)} placeholder="Meta: WhatsApp → API setup" /></label>
        <label>Business account id<input id="wa-waba" inputMode="numeric" autoComplete="off" value={waba} onChange={(e) => setWaba(e.target.value)} /></label>
      </div>
      <div className="row">
        <label>Number shown to patients (optional)<input id="wa-phone" autoComplete="off" maxLength={30} value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+91 98765 43210" /></label>
        <label>Access token<input id="wa-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} /></label>
      </div>
      <div className="actions"><button id="wa-connect" type="submit" disabled={busy || !pnid || !waba || token.length < 20 || info?.can_store_credentials === false}>Connect and check</button></div>
    </form>
  )

  return (
    <SettingsCard id="wacard" icon={MessageCircle} title="WhatsApp" sub={account ? account.display_phone || account.phone_number_id : 'Patients message you here, staff reply from the Inbox'}
      badge={account ? <KBadge tone={tone}>{STATUS_TEXT[account.status]}</KBadge> : <KBadge>Not connected</KBadge>}
      help={<>
        <p>In your Meta app, set the webhook callback to <b className="text-fg">{location.origin}/api/webhooks/whatsapp</b> and subscribe to “messages”.</p>
        <p>The token is stored encrypted and never shown again. Replies are sent only inside WhatsApp's 24-hour window, and never to a patient who opted out.</p>
      </>}>
      {account && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[13px] text-muted">Messages to this number arrive in your Inbox.</span>
          <div className="flex gap-1.5"><KBtn variant="outline" disabled={busy} onClick={() => void recheck()}>Check again</KBtn><KBtn variant="outline" onClick={() => void disconnect()}>Disconnect</KBtn></div>
        </div>
      )}
      {info && !info.can_store_credentials && <Warn>This server has no CHANNEL_SECRET_KEY, so a token cannot be stored. Ask whoever runs the server to set it.</Warn>}
      {account ? (
        <details className={SUB}><summary className="cursor-pointer text-[13px] font-semibold">Replace the connection</summary><div className="mt-3">{form}</div></details>
      ) : <div className={SUB}><b className="text-[13px]">Connect your number</b>{form}</div>}
      <Warn>{err}</Warn>
    </SettingsCard>
  )
}
