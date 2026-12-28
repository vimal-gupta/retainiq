import { useCallback, useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { useToast } from '../../components/Toast'
import { Card, Empty, Meta, Warn } from '../../components/ui'
import type { ReviewToolkitData } from './types'

type Action = 'printed' | 'copied' | 'downloaded_png' | 'downloaded_svg'

/** A QR code, a reception sheet and one neutral invitation for the clinic's review link. Nothing here sends anything. */
export function ReviewToolkit() {
  const { tab } = useApp()
  const { can } = useSession()
  const toast = useToast()
  const [data, setData] = useState<ReviewToolkitData | null>(null)
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    try { setData(await api<ReviewToolkitData>('/api/outreach/review-toolkit')); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'outreach') void load() }, [tab, load])

  // The record is for the clinic's activity log; failing to write it must not stop someone printing or copying.
  const record = (action: Action) => { api('/api/outreach/review-toolkit/activity', { body: { action } }).catch(() => {}) }
  const copy = async () => {
    try { await navigator.clipboard.writeText(data!.invitation!); toast('Invitation copied.'); record('copied') }
    catch { setErr('Could not copy. Select the text and copy it yourself.') }
  }
  const print = () => { record('printed'); window.print() }

  if (!data) return <Card title="Review toolkit"><Warn>{err}</Warn></Card>
  if (!data.review_url) {
    return (
      <Card title="Review toolkit">
        <Empty>{can('outreach.manage') ? 'Add your review link under Templates to get a QR code and invitation.' : 'Ask an admin to add your review link under Templates.'}</Empty>
      </Card>
    )
  }
  return (
    <>
      <Card title="Review QR code">
        <img id="toolkit-qr" src={data.qr_svg!} alt="QR code for your review page" width={220} height={220} />
        <Meta>Opens <a id="toolkit-open" href={data.review_url} target="_blank" rel="noopener noreferrer">{data.review_url}</a>. Check it is your review page before printing.</Meta>
        <div className="actions">
          <button id="toolkit-print" type="button" onClick={print}>Print reception sheet</button>
          <a id="toolkit-png" className="btnlink" href={data.qr_png!} download="review-qr.png" onClick={() => record('downloaded_png')}>Download PNG</a>
          <a id="toolkit-svg" className="btnlink" href={data.qr_svg!} download="review-qr.svg" onClick={() => record('downloaded_svg')}>Download SVG</a>
        </div>
      </Card>
      <Card title="Invitation">
        <div className="qmsg">{data.invitation}</div>
        <div className="actions"><button id="toolkit-copy" type="button" onClick={() => void copy()}>Copy invitation</button></div>
        <Meta>Invite every patient the same way. Do not offer anything in return, ask only happy patients, or press anyone to review while at the clinic.</Meta>
        <Warn>{err}</Warn>
      </Card>
      {tab === 'outreach' && createPortal(
        <div className="printsheet" aria-hidden="true">
          <h1>{data.clinic_name}</h1>
          <p>We welcome your honest feedback.</p>
          <img src={data.qr_svg!} alt="" />
          <p>Scan to leave a review.</p>
        </div>, document.body)}
    </>
  )
}
