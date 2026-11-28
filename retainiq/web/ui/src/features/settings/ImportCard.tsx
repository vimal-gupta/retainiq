// Data import (admin, owner): preview -> hash-bound confirm -> undo. Nothing is saved before the confirm.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, apiBlob, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useConfirm } from '../../components/ConfirmDialog'
import { useToast } from '../../components/Toast'
import { Upload } from 'lucide-react'
import { Badge, Empty, Meta, Warn } from '../../components/ui'
import { SettingsCard } from './SettingsCard'
import { rupees } from '../../lib/format'
import type { ConvertResult, ImportBatch, ImportReport } from './types'

const KINDS = ['patients', 'treatments', 'visits'] as const
type Kind = (typeof KINDS)[number]
const TITLE: Record<Kind, string> = { patients: 'Patients', treatments: 'Treatments', visits: 'Visits' }
const empty3 = (): Record<Kind, string> => ({ patients: '', treatments: '', visits: '' })

const textB64 = (t: string) => {
  const b = new TextEncoder().encode(t); let s = ''
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, Array.from(b.subarray(i, i + 0x8000)))
  return btoa(s)
}
const fileB64 = (file: File) => new Promise<string>((res, rej) => {
  const r = new FileReader()
  r.onload = () => res(String(r.result).split(',')[1] || ''); r.onerror = () => rej(r.error); r.readAsDataURL(file)
})
const num = (v: unknown) => Number(v ?? 0)

function Report({ rep }: { rep: ImportReport }) {
  const s = rep.summary, pc = rep.problem_counts
  const rows: [string, string][] = [
    ['Patients', `${s.patients_new} new · ${s.patients_already_imported} already imported · ${s.patients_matched_existing} matched an existing patient`],
    ['Treatments', `${s.episodes_new} new · ${s.episodes_already_imported} already imported` + (rep.new_treatments.length ? ` · adding to the clinic's list: ${rep.new_treatments.join(', ')}` : '')],
    ['Visits', `${s.visits_new} new · ${s.visits_already_imported} already imported · revenue ${rupees(num(s.revenue_paise))}` + (s.visit_first ? ` · ${s.visit_first} to ${s.visit_last}` : '')],
    ['Consent', `${s.consent_granted} granted (with evidence) · ${s.consent_revoked} revoked · ${s.consent_unknown} unknown` + (s.consent_downgraded ? ` · ${s.consent_downgraded} marked "granted" without a date and source, imported as unknown` : '')],
  ]
  const unknown = Object.entries(rep.unknown_treatments)
  return (
    <>
      <dl>{rows.map(([a, b]) => <div key={a} style={{ display: 'contents' }}><dt>{a}</dt><dd>{b}</dd></div>)}</dl>
      <div className={pc.error ? 'warn' : 'ok'}>
        {pc.error ? `${pc.error} error${pc.error > 1 ? 's' : ''} (nothing will be imported until they are fixed) · ${pc.warning} warning${pc.warning === 1 ? '' : 's'}` : `No errors · ${pc.warning} warning${pc.warning === 1 ? '' : 's'}`}
      </div>
      {rep.problems.length > 0 && (
        <div className="list">
          {rep.problems.map((p, i) => (
            <div className="item" key={i}>
              <span><Badge cls={p.severity === 'error' ? 'overdue' : 'unknown'}>{p.severity}</Badge>{` ${p.file} · line ${p.line || '–'}${p.field ? ' · ' + p.field : ''}`}</span>
              <span className="sub2">{p.message}</span>
            </div>
          ))}
          {!!rep.problems_truncated && <Meta>{`…and ${rep.problems_truncated} more.`}</Meta>}
        </div>
      )}
      {unknown.length > 0 && <div className="warn">{`Treatments not in this clinic's list: ${unknown.map(([n, c]) => `${n} (${c})`).join(', ')}. Add them in the list above, or tick "Add treatments that are not in this clinic's list".`}</div>}
      {rep.nothing_new && <div className="ok">Nothing new to import: everything in these files is already in the clinic.</div>}
    </>
  )
}

export function ImportCard() {
  const { tab, invalidateDash } = useApp()
  const toast = useToast()
  const confirm = useConfirm()
  const fileRefs = { patients: useRef<HTMLInputElement>(null), treatments: useRef<HTMLInputElement>(null), visits: useRef<HTMLInputElement>(null) }
  const [gen, setGen] = useState(empty3())
  const [genShown, setGenShown] = useState(false)
  const [notes, setNotes] = useState(''), [ack, setAck] = useState(false), [create, setCreate] = useState(false)
  const [conv, setConv] = useState<{ counts: ConvertResult['counts']; warnings: string[] } | null>(null)
  const [converting, setConverting] = useState(false), [previewing, setPreviewing] = useState(false), [committing, setCommitting] = useState(false)
  const [rep, setRep] = useState<ImportReport | null>(null)   // the previewed report; its hash is what a commit must present
  const [err, setErr] = useState('')
  const [batches, setBatches] = useState<ImportBatch[] | null>(null)
  const reset = () => setRep(null)

  const loadHistory = useCallback(async () => {
    try { setBatches(await api<ImportBatch[]>('/api/import/batches')) } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'settings') void loadHistory() }, [tab, loadHistory])

  const payload = async () => {
    const p: Record<string, unknown> = { names: {} as Record<string, string>, create_missing_treatments: create }
    const names = p.names as Record<string, string>
    for (const k of KINDS) {
      const f = fileRefs[k].current?.files?.[0]
      if (gen[k].trim()) { p[k] = textB64(gen[k]); names[k] = k + ' (from notes).csv' }
      else if (f) { p[k] = await fileB64(f); names[k] = f.name }
    }
    return p
  }
  const netErr = (e: unknown, fallback?: string) => setErr(e instanceof ApiError && e.status !== 0 ? e.message : fallback ?? 'Network error.')

  const template = async (k: Kind) => {
    try {
      const blob = await apiBlob('/api/import/templates/' + k)
      const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = k + '.csv'; a.click()
      setTimeout(() => URL.revokeObjectURL(a.href), 1000)
    } catch (e) { netErr(e) }
  }
  const pickNotes = async (f: File | undefined) => {
    if (!f) return
    if (f.size > 200000) { setErr('That file is too large for one conversion; split it.'); return }
    setNotes(await f.text())
  }
  const convert = async () => {
    setErr(''); reset(); setConv(null)
    if (!notes.trim()) { setErr('Paste or choose some text first.'); return }
    if (!ack) { setErr('Tick the box to confirm the text may be sent to the AI provider.'); return }
    setConverting(true)
    try {
      const j = await api<ConvertResult>('/api/import/convert', { body: { text: notes, acknowledged: true } })
      setGen(j.csvs)
      for (const k of KINDS) { try { if (fileRefs[k].current) fileRefs[k].current!.value = '' } catch { /* the generated table replaces the file */ } }
      setGenShown(true); setConv({ counts: j.counts, warnings: j.warnings })
    } catch (e) { netErr(e) } finally { setConverting(false) }
  }
  const preview = async () => {
    setErr(''); reset()
    const p = await payload()
    if (!KINDS.some((k) => p[k])) { setErr('Choose at least one file.'); return }
    setPreviewing(true)
    try { setRep(await api<ImportReport>('/api/import/preview', { body: p })) } catch (e) { netErr(e) } finally { setPreviewing(false) }
  }
  const commit = async () => {
    if (!rep?.can_commit) return
    setErr(''); setCommitting(true)
    try {
      const p = await payload()
      const j = await api<Record<string, number>>('/api/import/commit', { body: { ...p, hash: rep.hash } })
      toast(`Imported ${j.patients_new} patients, ${j.episodes_new} treatments and ${j.visits_new} visits.`)
      reset(); invalidateDash()
      for (const k of KINDS) { try { if (fileRefs[k].current) fileRefs[k].current!.value = '' } catch { /* ignore */ } }
      setGen(empty3()); setGenShown(false); setNotes(''); setConv(null)
      void loadHistory()
    } catch (e) {
      if (e instanceof ApiError && e.status !== 0) { setErr(e.message); if (e.status === 409) reset() }
      else setErr('Network error. Nothing was lost: preview again before importing.')
    } finally { setCommitting(false) }
  }
  const undo = async (b: ImportBatch) => {
    if (!(await confirm({ message: 'Undo this import? The patients, treatments and visits it created are removed. This only works while nothing has been added to them.', confirmLabel: 'Undo import' }))) return
    try { await api(`/api/import/batches/${b.batch_id}/undo`, { method: 'POST' }); toast('Import undone.'); invalidateDash(); void loadHistory() } catch (e) { netErr(e) }
  }

  const n = rep ? num(rep.summary.patients_new) + num(rep.summary.episodes_new) + num(rep.summary.visits_new) : 0
  return (
    <SettingsCard id="importcard" icon={Upload} title="Import data" sub="Patients, treatments and visits from CSV files"
      help={<>
        <p>Use any of the three files; start with the patients file. Nothing is saved until you have previewed and confirmed, and an import can be undone while nothing has been added to it.</p>
        <p>Imported patients are never given messaging consent unless the file states it with a date and a source.</p>
        <p>Dates are YYYY-MM-DD or day-first DD/MM/YYYY. Phone numbers are 10-digit Indian mobiles. Each row needs your own id (<code>external_id</code>) so the files can refer to one another and a file can be re-imported safely.</p>
      </>}>
      <details id="impai">
        <summary>Your records are not in CSV? Convert notes with AI</summary>
        <label>Paste notes, or choose a text file<textarea id="imp-notes" rows={6} maxLength={60000} value={notes} onChange={(e) => setNotes(e.target.value)}
          placeholder="e.g. Asha Rao 98765 43210 - root canal started 10 Sep 2026, sitting 2 on 17 Sep, paid 1500" /></label>
        <label>Text file<input type="file" id="imp-notesfile" accept=".txt,text/plain" onChange={(e) => void pickNotes(e.target.files?.[0])} /></label>
        <label className="check"><input type="checkbox" id="imp-ack" checked={ack} onChange={(e) => setAck(e.target.checked)} /> I understand this text, which contains patient details, is sent to the AI provider</label>
        <div className="actions"><button id="imp-convert" type="button" className="ghost" disabled={converting} onClick={() => void convert()}>{converting ? 'Converting…' : 'Convert to CSV'}</button></div>
        <Meta>The AI only reads the text. It never records consent (everyone is imported as unknown) and nothing is saved: the result below is checked by the same preview. Up to 60,000 characters at a time. Review and correct the generated tables before previewing.</Meta>
        <div id="impwarn">
          {conv && <div className="ok">{`Found ${conv.counts.patients} patients, ${conv.counts.treatments} treatments, ${conv.counts.visits} visits. Review the tables below, then Preview.`}</div>}
          {conv?.warnings.map((w, i) => <div className="warn" key={i}>{w}</div>)}
        </div>
      </details>
      {KINDS.map((k) => (
        <div className="row" key={k}>
          <label>{TITLE[k]}<input type="file" id={'imp-' + k} accept=".csv,text/csv" ref={fileRefs[k]} onChange={reset} /></label>
          <span style={{ alignSelf: 'end' }}><button className="ghost" type="button" onClick={() => void template(k)}>Template</button></span>
        </div>
      ))}
      <div id="impgen" hidden={!genShown}>
        <Meta>Generated from your notes. Edit anything that is wrong; these replace the chosen files.</Meta>
        {KINDS.map((k) => (
          <label key={k}>{TITLE[k]} (CSV)<textarea id={'impg-' + k} rows={5} spellCheck={false} value={gen[k]} onChange={(e) => { setGen({ ...gen, [k]: e.target.value }); reset() }} /></label>
        ))}
      </div>
      <label className="check"><input type="checkbox" id="imp-create" checked={create} onChange={(e) => { setCreate(e.target.checked); reset() }} /> Add treatments that are not in this clinic's list</label>
      <div className="actions"><button id="imp-preview" type="button" disabled={previewing} onClick={() => void preview()}>Preview (nothing is saved)</button></div>
      <Warn><span id="imperr">{err}</span></Warn>
      <div id="imprep">{rep && <Report rep={rep} />}</div>
      <div className="actions">
        <button id="imp-commit" type="button" hidden={!rep?.can_commit} disabled={committing} onClick={() => void commit()}>{`Import ${n.toLocaleString('en-IN')} record${n === 1 ? '' : 's'}`}</button>
      </div>
      <h3 className="border-t border-border pt-3 text-[13px] font-semibold">Previous imports</h3>
      <div id="imphist" className="rows">
        {batches && !batches.length && <Empty>No imports yet.</Empty>}
        {batches?.map((b) => (
          <div className="fu" key={b.batch_id}>
            <div className="who">
              <span>{`${b.created_at.slice(0, 10)} · ${b.counts.patients} patients, ${b.counts.treatments} treatments, ${b.counts.visits} visits`}</span>
              <div className="sub2">{`${b.by} · ${b.files.join(', ')}${b.status === 'undone' ? ' · undone ' + (b.undone_at || '').slice(0, 10) : ''}`}</div>
            </div>
            <div className="act">
              {b.status === 'undone' ? <Badge cls="unknown">undone</Badge>
                : b.can_undo ? <button type="button" className="ghost" onClick={() => void undo(b)}>Undo</button>
                : <span className="sub2">{'Cannot undo: ' + Object.entries(b.blockers).map(([k, c]) => `${c} ${k}`).join(', ') + ' added since'}</span>}
            </div>
          </div>
        ))}
      </div>
    </SettingsCard>
  )
}
